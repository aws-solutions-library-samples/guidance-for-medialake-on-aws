"""reviews-scheduled worker Lambda entry point.

Sole EventBridge Scheduler target for per-review timeout AND SLA-breach fires,
discriminated by the payload's ``kind``. The schedule payload
``{kind, tenant_id, review_id, schedule_ref}`` is **untrusted input**:
the worker re-fetches the review via tenant keys and no-ops unless

  payload ``schedule_ref`` == the stored ref FOR THE PAYLOAD'S ``kind``
  AND the stored instant (``timeout_at`` / ``due_at``) has elapsed
  AND the conditional write (non-terminal + ``version``) succeeds.

A stale schedule can therefore never fire against a later revision cycle.

- ``kind=timeout``: apply ``timeout_action`` — ``auto_approve`` → ``approved``,
  ``auto_reject`` → ``rejected`` (both ``decided_by: system``, routed to the
  workflow's approve/reject path via ``SendTaskSuccess``); ``fail`` → status
  ``timed_out`` + ``SendTaskFailure(review_timed_out)``. ``subject_states`` is
  preserved as-is and partial ``subjectDecisions[]`` ride the callback.
  Both schedules are deleted; ``ReviewDecisionSubmitted`` publishes with the
  timeout result. Audit records which mechanism fired (primary scheduler vs SFN
  heartbeat reconcile).
- ``kind=sla``: flag the review overdue once and publish ``ReviewSlaBreached``
  once (idempotent via a conditional write on ``sla_breached_at``). Count the
  review's staffing; if nobody can pick it up, flag ``needs_staffing`` and
  the ``ReviewSlaBreached`` event notifies the requester.

Row closure on timeout is handled by the Streams indexer pass (the finalizing
``METADATA`` MODIFY) — this worker only performs the conditional status write.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import ReviewSlaBreached, review_origin, review_subject
from domain.models import Review, ReviewStatus, TimeoutAction
from domain.state_machine import is_decision_finalizing

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.request_context import get_request_context
from shared_utilities.time_utils import from_iso, utc_now

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_ENV = "REVIEWS_TABLE_NAME"

KIND_TIMEOUT = "timeout"
KIND_SLA = "sla"

_SYSTEM = "system"
_ERROR_REVIEW_TIMED_OUT = "review_timed_out"

# Timeout action → (new status, decision verb for the consolidated event).
_TIMEOUT_STATUS: dict[TimeoutAction, ReviewStatus] = {
    TimeoutAction.AUTO_APPROVE: ReviewStatus.APPROVED,
    TimeoutAction.AUTO_REJECT: ReviewStatus.REJECTED,
    TimeoutAction.FAIL: ReviewStatus.TIMED_OUT,
}
_TIMEOUT_VERB: dict[TimeoutAction, str] = {
    TimeoutAction.AUTO_APPROVE: "approve",
    TimeoutAction.AUTO_REJECT: "reject",
    TimeoutAction.FAIL: "timed_out",
}


def _repo_for(tenant_id: str) -> Any:
    from infra.repositories import ReviewRepository

    return ReviewRepository(os.environ[TABLE_ENV], tenant_id)


def _now_iso() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


def _has_elapsed(instant_iso: str | None) -> bool:
    """Whether a stored ISO instant has passed (untrusted-payload re-check)."""
    if not instant_iso:
        return False
    try:
        return from_iso(instant_iso) <= utc_now()
    except (TypeError, ValueError):
        return False


def _stored_ref_for(review: Review, kind: str) -> str | None:
    """The fencing ref stored on the review FOR THE PAYLOAD'S kind."""
    if kind == KIND_TIMEOUT:
        return review.timeout_schedule_ref
    if kind == KIND_SLA:
        return review.sla_schedule_ref
    return None


def _stored_instant_for(review: Review, kind: str) -> str | None:
    """The instant that must have elapsed for the payload's kind."""
    if kind == KIND_TIMEOUT:
        return review.timeout_at
    if kind == KIND_SLA:
        return review.due_at
    return None


def _subject_decisions(review: Review) -> list[dict]:
    """Partial per-subject decisions for the SFN callback / event.

    ``subject_states`` (hydrated from the SUBJECT# rows) is projected as the
    *decided* subjects only (undecided ones are omitted) into the
    ``{subjectKey, ref, decision}`` shape the workflow consumes.
    """
    decided: list[dict] = []
    for subject in review.subjects():
        key = subject.subject_key
        state = review.subject_states.get(key)
        if state is not None and state.decision.value != "undecided":
            decided.append(
                {
                    "subjectKey": key,
                    "ref": subject.ref.model_dump(mode="json", by_alias=True),
                    "decision": state.decision.value,
                }
            )
    return decided


def _bind_context(review: Review) -> None:
    """Bind tenant onto the request context so published events carry tenant_id."""
    ctx = get_request_context()
    ctx.tenant_id = review.tenant_id


# ---------------------------------------------------------------------------
# kind = timeout
# ---------------------------------------------------------------------------


def _handle_timeout(payload: dict[str, Any], review: Review) -> None:
    """Apply the timeout action under the untrusted-payload fencing rules."""
    from infra import sfn_callback
    from infra.scheduler import ReviewScheduler

    now_iso = _now_iso()

    repo = _repo_for(review.tenant_id)
    # The gateway's conditional write is the final fence: a review that already
    # finalized (a real decision won, or a prior timeout) is ILLEGAL_FROM and the fire is
    # a no-op — never re-decides. An unrelated version bump (a checklist tick) is a lost
    # race, not a reason to drop the one-shot timeout: re-read and retry while the stored
    # timeout still names an elapsed instant (for timeouts).
    from domain.state_machine import TransitionResult

    fired_ref = review.timeout_schedule_ref
    result = TransitionResult.VERSION_MOVED
    for _ in range(3):
        # Recompute from the review being written: a retry reads a fresh row whose
        # timeout_action may have been edited since the fire started.
        action = review.timeout_action
        new_status = _TIMEOUT_STATUS[action]
        verb = _TIMEOUT_VERB[action]
        extra: dict[str, Any] = {"timed_out": True, "timeout_result": action.value}
        if action in (TimeoutAction.AUTO_APPROVE, TimeoutAction.AUTO_REJECT):
            extra["decided_by"] = _SYSTEM
            extra["decision"] = verb
        result = repo.transition(review, new_status=new_status, now_iso=now_iso, extra_attrs=extra)
        if result is not TransitionResult.VERSION_MOVED:
            break
        fresh = repo.get_review(review.review_id)
        if (
            fresh is None
            or fresh.timeout_schedule_ref != fired_ref
            or not _has_elapsed(fresh.timeout_at)
        ):
            result = TransitionResult.ILLEGAL_FROM  # superseded: a new deadline exists
            break
        review = fresh
    if result is TransitionResult.VERSION_MOVED:
        raise RuntimeError(f"review {review.review_id} kept moving; let the schedule retry")
    if result is not TransitionResult.APPLIED:
        logger.info(
            "Timeout fire no-op — review already finalized or superseded",
            extra={"review_id": review.review_id, "result": result.value},
        )
        return

    review.status = new_status  # reflect the applied write for the callback/event
    subject_decisions = _subject_decisions(review)

    # Resume the paused workflow (no-op for non-workflow reviews). auto_* route
    # down the approve/reject path (SendTaskSuccess); fail takes the error path.
    if action == TimeoutAction.FAIL:
        sfn_callback.send_failure(
            review,
            error=_ERROR_REVIEW_TIMED_OUT,
            cause="review timed out with no decision",
            subject_decisions=subject_decisions,
            stamper=repo,
        )
    else:
        sfn_callback.send_success(
            review,
            {
                "reviewId": review.review_id,
                "decision": verb,
                "decidedBy": _SYSTEM,
                "notes": "",
                "revisionCycle": review.revision_cycle,
                "subjectDecisions": subject_decisions,
                "timeoutResult": action.value,
            },
            stamper=repo,
        )

    # Decision/cancel/timeout delete BOTH schedules.
    ReviewScheduler().delete_both(review_id=review.review_id, tenant_id=review.tenant_id)

    mechanism = payload.get("mechanism", "scheduler")
    # The canonical builder: consumers need the title, the requester and the
    # agent execution, and the notifications bridge drops an event with no requester.
    from domain.events import decision_submitted_event

    publish_event(
        decision_submitted_event(
            review, decision=verb, decided_by=_SYSTEM, subject_decisions=subject_decisions
        )
    )
    logger.info(
        "Applied timeout action",
        extra={
            "review_id": review.review_id,
            "action": action.value,
            "status": new_status.value,
            "mechanism": mechanism,
        },
    )


# ---------------------------------------------------------------------------
# kind = sla
# ---------------------------------------------------------------------------


def needs_staffing(review: Review, repo: Any) -> bool:
    """Nobody can pick the review up: unassigned, and its queue has no members.

    Members can be users or teams; a queue with only team members counts as staffed even if
    a team is empty (rosters are not read here). Admins are not counted: they see every
    queue but are not its staff.
    """
    if review.assignees:
        return False
    return not repo.list_queue_members(review.tenant_id, review.queue_id)


def _handle_sla(review: Review, _unused: Any = None) -> None:
    """Flag overdue + publish ``ReviewSlaBreached`` once."""
    repo = _repo_for(review.tenant_id)
    unstaffed = needs_staffing(review, repo)

    # Idempotent-once conditional write on ``sla_breached_at`` — a second SLA
    # fire (or the SFN heartbeat reconcile) is a silent no-op and never
    # re-publishes.
    if not repo.mark_sla_breached(review, breached_at=_now_iso(), needs_staffing=unstaffed):
        logger.info("SLA breach already recorded — no-op", extra={"review_id": review.review_id})
        return

    # ReviewSlaBreached carries ``needs_staffing`` so Notifications tells the requester
    # (and admins) when nobody can pick the review up.
    publish_event(
        ReviewSlaBreached(
            review_id=review.review_id,
            due_at=review.due_at,
            queue_id=review.queue_id,
            needs_staffing=unstaffed,
            title=review.title,
            requested_by=review.created_by,
            **review_origin(review),
            **review_subject(review),
        )
    )
    logger.info(
        "Recorded SLA breach",
        extra={"review_id": review.review_id, "needs_staffing": unstaffed},
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def process_fire(payload: dict[str, Any]) -> None:
    """Handle one Scheduler fire payload (untrusted)."""
    kind = payload.get("kind")
    tenant_id = payload.get("tenant_id")
    review_id = payload.get("review_id")
    schedule_ref = payload.get("schedule_ref")

    if kind not in (KIND_TIMEOUT, KIND_SLA) or not tenant_id or not review_id:
        logger.warning("Ignoring malformed scheduler payload", extra={"kind": kind})
        return

    review = _repo_for(tenant_id).get_review(review_id)
    if review is None:
        # Orphaned schedule (item write failed / already purged) — safe no-op.
        logger.info("Scheduler fire for unknown review — no-op", extra={"review_id": review_id})
        return

    _bind_context(review)

    # Fence 1: payload ref must equal the stored ref FOR THIS KIND. A
    # stale ref (superseded by a replace) can never fire against a later cycle.
    stored_ref = _stored_ref_for(review, kind)
    if not schedule_ref or schedule_ref != stored_ref:
        logger.info(
            "Stale/mismatched schedule ref — no-op",
            extra={"review_id": review_id, "kind": kind},
        )
        return

    # A review that already finalized has no live schedule to honour.
    if is_decision_finalizing(review.status):
        logger.info(
            "Review already finalized — no-op",
            extra={"review_id": review_id, "kind": kind, "status": review.status.value},
        )
        return

    # Fence 2: the stored instant for this kind must have elapsed (guards a
    # payload that arrives early or references the wrong instant).
    if not _has_elapsed(_stored_instant_for(review, kind)):
        logger.info(
            "Stored instant not yet elapsed — no-op",
            extra={"review_id": review_id, "kind": kind},
        )
        return

    if kind == KIND_TIMEOUT:
        _handle_timeout(payload, review)
    else:
        _handle_sla(review)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """Process a Scheduler-delivered timeout / SLA-breach payload (untrusted)."""
    process_fire(event)
