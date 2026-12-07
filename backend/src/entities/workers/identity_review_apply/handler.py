"""Identity review apply worker: a reviewer's decision on an identity proposal takes effect.. Rule ``IdentityReviewDecidedRule`` delivers every
``ReviewDecisionSubmitted`` whose ``detail.purpose`` is ``identity.proposal`` (retry 3, max
age 1 h, DLQ with an alarm). For each event the worker:

1. Reads the review back from the Reviews API (``infra.reviews_reader``, SigV4 under this
   role, ``X-Source-Service: entities-identity-review-apply``, the event's tenant). It goes
   on only if the review is decided, its payload names the event's proposal and its stored
   identity decision equals the event's. A mismatch or a 403/404 logs ERROR and stops; a
   5xx or a timeout raises so the event is retried.
2. Loads the proposal row. A closed proposal is a no-op (a replay); a missing one (purged or
   erased) publishes ``IdentityProposalApplyFailed {reason: proposal_gone}``.
3. Applies the decision through ``infra.identity_proposal_apply`` (the same per-kind rule
   the voices decide route uses), with the deciding user as the Activity actor.
4. Closes the proposal; the repository hook publishes ``IdentityProposalClosed``.

A safeguard refusal (rule 1, two voices heard in one window, for example) closes
nothing: ``IdentityProposalApplyFailed {reason: <code>}`` makes the Reviews service open a
retry item carrying ``apply_error``.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import IdentityProposalApplyFailed
from infra import reviews_reader
from infra import voice_registry_ops as ops
from infra.identity_proposal_apply import ApplyRefused, ProposalApplier, user_activity

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

PURPOSE = "identity.proposal"

#: Review statuses that carry a reviewer's decision.
_DECIDED = frozenset({"approved", "rejected"})

#: Decision fields compared between the event and the stored decision (snake_case).
_DECISION_FIELDS = (
    ("decision", "decision"),
    ("survivor_id", "survivorId"),
    ("target_entity_id", "targetEntityId"),
    ("chosen_entity_id", "chosenEntityId"),
)

_applier: ProposalApplier | None = None


def _get_applier() -> ProposalApplier:
    global _applier  # noqa: PLW0603
    if _applier is None:
        _applier = ProposalApplier()
    return _applier


def _first(mapping: dict[str, Any], *names: str) -> Any:
    for name in names:
        if mapping.get(name) not in (None, ""):
            return mapping[name]
    return None


def _event_decision(reference: dict[str, Any]) -> dict[str, str]:
    """The event's decision as snake_case fields (absent ones dropped)."""
    found: dict[str, str] = {}
    for snake, camel in _DECISION_FIELDS:
        value = _first(reference, camel, snake)
        if value:
            found[snake] = str(value)
    return found


def _stored_decision(review: dict[str, Any]) -> dict[str, str] | None:
    """The latest recorded identity decision of the review, as snake_case fields."""
    decisions = [d for d in review.get("decisions") or [] if isinstance(d, dict)]
    decisions.sort(key=lambda d: str(d.get("decidedAt") or ""))
    for record in reversed(decisions):
        stored = record.get("identityDecision")
        if isinstance(stored, dict) and stored.get("decision"):
            return _event_decision(stored)
    return None


def _publish_failed(
    tenant_id: str, review_id: str, kind: str, proposal_id: str, reason: str, message: str
) -> None:
    publish_event(
        IdentityProposalApplyFailed(
            tenant_id=tenant_id,
            review_id=review_id,
            proposal_kind=kind,
            proposal_id=proposal_id,
            reason=reason,
            message=message[:500],
        )
    )


def _record_applied(
    tenant_id: str, persons: list[str], details: dict[str, Any], user_id: str
) -> None:
    for person in dict.fromkeys(
        p for p in persons if p and ":" not in p and not p.startswith(("vs_", "fc_"))
    ):
        ops.record_activity(
            tenant_id, person, "identity.review_applied", details, user_activity(user_id)
        )


def process(detail: dict[str, Any]) -> str:
    """Apply one decision event. Returns the outcome (for metrics and logs)."""
    if str(detail.get("purpose") or "") != PURPOSE:
        return "not_identity_proposal"
    tenant_id = str(_first(detail, "tenant_id", "tenantId") or "")
    review_id = str(_first(detail, "review_id", "reviewId") or "")
    reference = detail.get("identity_proposal") or detail.get("identityProposal") or {}
    if not (tenant_id and review_id and isinstance(reference, dict) and reference):
        logger.error("Decision event without tenant, review or proposal reference")
        return "malformed"
    kind = str(_first(reference, "proposalKind", "proposal_kind") or "")
    proposal_id = str(_first(reference, "proposalId", "proposal_id") or "")
    wanted = _event_decision(reference)
    log = {"tenant_id": tenant_id, "review_id": review_id, "kind": kind, "proposal_id": proposal_id}

    # 1. The signed re-read: the event is a notification, the review is the authority.
    try:
        review = reviews_reader.get_review(tenant_id, review_id)
    except reviews_reader.ReviewReadRefused as exc:
        logger.error(
            "Reviews refused the re-read; not applying", extra={**log, "status": exc.status}
        )
        return "read_refused"
    payload = review.get("identityProposal") or {}
    mismatch = (
        str(review.get("purpose") or "") != PURPOSE
        or str(review.get("status") or "") not in _DECIDED
        or str(payload.get("proposalId") or "") != proposal_id
        or str(payload.get("proposalKind") or "") != kind
        or _stored_decision(review) != wanted
    )
    if mismatch:
        logger.error("The stored review does not match the decision event; not applying", extra=log)
        return "mismatch"
    user_id = str(review.get("decidedBy") or detail.get("decided_by") or "")

    # 2. The proposal row.
    applier = _get_applier()
    row = applier.load(tenant_id, kind, proposal_id)
    if row is None:
        _publish_failed(tenant_id, review_id, kind, proposal_id, "proposal_gone", "")
        return "proposal_gone"
    if str(row.get("status") or "") != "open":
        logger.info("Proposal already closed; nothing to apply", extra=log)
        return "already_closed"

    # 3. Apply, 4. close.
    try:
        status = applier.apply(tenant_id, kind, row, wanted, user_id=user_id, review_id=review_id)
    except ApplyRefused as exc:
        logger.warning("A safeguard refused the decision", extra={**log, "code": exc.code})
        _publish_failed(tenant_id, review_id, kind, proposal_id, exc.code, str(exc))
        return "refused"
    applier.close(tenant_id, kind, row, status, user_id or "reviewer")
    _record_applied(
        tenant_id,
        [
            str(row.get("a") or ""),
            str(row.get("b") or ""),
            *(v for k, v in wanted.items() if k != "decision"),
        ],
        {"reviewId": review_id, "proposalKind": kind, "proposalId": proposal_id, "outcome": status},
        user_id,
    )
    logger.info("Applied an identity review decision", extra={**log, "outcome": status})
    return "applied"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """EventBridge target: one ``ReviewDecisionSubmitted`` per invocation."""
    outcome = process(event.get("detail") or {})
    metrics.add_metric(name=f"IdentityReviewApply_{outcome}", unit=MetricUnit.Count, value=1)
    return {"outcome": outcome}
