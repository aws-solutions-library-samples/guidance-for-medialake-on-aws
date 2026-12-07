"""Step Functions task-token custody — the SOLE SendTask* module.

The task token is a bearer credential. It enters once (the node's create call),
lives only as the review item's ``step_token``, and is resumed **only** here.
Decision, timeout, cancel, and asset-deletion paths all resume the workflow
through this module.

After a successful ``SendTaskSuccess``/``SendTaskFailure`` the module stamps
``callback_delivered_at`` on the review item, so the idempotent
decision-replay path can re-drive an un-delivered callback. **The token is never
logged.**
"""

from __future__ import annotations

import json
from typing import Any, Protocol

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_sfn_client: Any = None

# Canonical failure error codes (lowercase enum).
ERROR_REVIEW_CANCELLED = "review_cancelled"
ERROR_ASSET_DELETED = "asset_deleted"
ERROR_REVIEW_TIMED_OUT = "review_timed_out"


class _ReviewLike(Protocol):
    """The review facts the callback needs (avoids importing the whole model)."""

    review_id: str
    tenant_id: str
    step_token: str | None
    workflow_execution_id: str | None


class _CallbackStamper(Protocol):
    """Stamps ``callback_delivered_at`` after a successful callback."""

    def stamp_callback_delivered(self, review_id: str, delivered_at: str) -> None: ...


def _client() -> Any:
    global _sfn_client
    if _sfn_client is None:
        _sfn_client = boto3.client("stepfunctions")
    return _sfn_client


def _is_workflow_review(review: _ReviewLike) -> bool:
    """Only a workflow review whose token is still unspent can resume its pipeline.

    A task token resumes the execution once. After a callback was delivered (for example
    the request_changes success that ended the wait) a second call fails with
    TaskTimedOut/InvalidToken; a later cancel of that review raised after its status was
    already committed. Nothing is waiting any more, so there is nothing to send.
    """
    return bool(review.step_token) and not getattr(review, "callback_delivered_at", None)


def send_success(
    review: _ReviewLike,
    decision_payload: dict[str, Any],
    *,
    stamper: _CallbackStamper | None = None,
) -> bool:
    """Resume a paused workflow with the decision outcome.

    ``decision_payload`` carries ``{decision, decidedBy, notes, revisionCycle}``
    plus ``subjectDecisions[]`` for segmented reviews. Returns True
    if the callback was delivered (and stamped), False for a non-workflow review.
    Never logs the token.
    """
    if not _is_workflow_review(review):
        return False
    _client().send_task_success(
        taskToken=review.step_token,
        output=json.dumps(decision_payload, default=str),
    )
    _stamp(review, stamper)
    logger.info(
        "Workflow resumed (SendTaskSuccess)",
        extra={"review_id": review.review_id, "decision": decision_payload.get("decision")},
    )
    return True


#: SendTaskFailure ``cause`` limit (characters).
CAUSE_MAX = 32_768


def bounded_cause(cause: str, subject_decisions: list[dict] | None) -> str:
    """Serialize the failure cause as VALID JSON within :data:`CAUSE_MAX`.

    The old code cut the serialized string at 256 characters (a limit SFN does not
    have), so the pipeline's error path received half a JSON document and lost the
    partial subject decisions it needed for recovery. Now whole subject decisions are
    kept while they fit; ``truncated`` and ``subjectDecisionCount`` say what was dropped.
    The reason itself is shortened until the SERIALIZED form fits: escaping can make it
    far longer than its input (one emoji becomes a 12-character surrogate pair).
    """
    decisions = list(subject_decisions or [])

    def dump(reason: str, kept: list[dict], truncated: bool) -> str:
        payload: dict = {"cause": reason}
        if kept or (decisions and not truncated):
            payload["subjectDecisions"] = kept
        if truncated:
            payload["truncated"] = True
            payload["subjectDecisionCount"] = len(decisions)
        return json.dumps(payload, default=str)

    reason = cause or ""
    text = dump(reason, decisions, False)
    if len(text) <= CAUSE_MAX:
        return text
    # Over budget: keep a bounded reason, then as many whole decisions as still fit.
    reason = _fit_reason(reason, lambda r: len(dump(r, [], True)) <= CAUSE_MAX // 8)
    kept: list[dict] = []
    for decision in decisions:
        if len(dump(reason, [*kept, decision], True)) > CAUSE_MAX:
            break
        kept.append(decision)
    if not decisions or len(kept) == len(decisions):
        reason = _fit_reason(cause or "", lambda r: len(dump(r, kept, True)) <= CAUSE_MAX)
    return dump(reason, kept, True)


def _fit_reason(reason: str, fits) -> str:
    """The longest prefix of ``reason`` for which ``fits`` holds (binary search)."""
    if fits(reason):
        return reason
    low, high = 0, len(reason)
    while low < high:
        mid = (low + high + 1) // 2
        if fits(reason[:mid]):
            low = mid
        else:
            high = mid - 1
    return reason[:low]


def send_failure(
    review: _ReviewLike,
    *,
    error: str,
    cause: str = "",
    subject_decisions: list[dict] | None = None,
    stamper: _CallbackStamper | None = None,
) -> bool:
    """Fail a paused workflow so the pipeline routes its error path.

    Used for ``review_cancelled`` (cancel), ``asset_deleted``, and
    ``review_timed_out`` reconciliation. Partial ``subject_decisions[]`` are
    preserved in the cause for audit (partial-decision preservation).
    Returns True if delivered, False for a non-workflow review.
    """
    if not _is_workflow_review(review):
        return False
    _client().send_task_failure(
        taskToken=review.step_token,
        error=error,
        cause=bounded_cause(cause, subject_decisions),
    )
    _stamp(review, stamper)
    logger.info(
        "Workflow failed (SendTaskFailure)",
        extra={"review_id": review.review_id, "error": error},
    )
    return True


def _stamp(review: _ReviewLike, stamper: _CallbackStamper | None) -> None:
    """Stamp ``callback_delivered_at`` after a successful callback."""
    if stamper is not None:
        stamper.stamp_callback_delivered(review.review_id, utc_iso())
