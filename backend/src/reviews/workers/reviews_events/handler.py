"""reviews-events worker Lambda entry point.

Consumes the reviews-events SQS queue (fed by EventBridge rules on the tenant
bus) and branches on the wrapped EventBridge ``detail-type``:

- ``AssetMovedToTrash`` / ``AssetPermanentlyDeleted``: query GSI4 for
  active reviews referencing the asset; transition each to ``cancelled``
  (conditional non-terminal + version, reason ``asset_deleted``); annotations
  are preserved (never deleted); workflow-triggered reviews call back
  ``SendTaskFailure(asset_deleted)``; both per-review schedules are deleted; a
  ``ReviewAssetDeleted`` event is published. Remaining open assignment rows are
  closed by the Streams indexer pass (``cancelled`` is decision-finalizing) —
  closure is idempotent, so nothing is duplicated here.
- ``AgentHumanReviewNeeded``: map the detail to a creation command
  and call the SINGLE domain creation service (``create_review`` with
  the same ports the API uses: validation, GSI4 duplicate check, schedule-first,
  persist, publish ``ReviewCreated``).
- ``IdentityProposalOpened`` / ``IdentityProposalClosed`` /
  ``IdentityProposalApplyFailed`` (person-faces, source ``media-lake.entities``):
  one ``identity.proposal`` item per (tenant, kind, proposal id) under a deterministic
  id (a redelivery writes nothing), assigned to the tenant's identity review team when
  the event names one and unassigned otherwise; a proposal closed elsewhere cancels
  its open item; an apply failure either closes the item (``proposal_gone``) or opens
  a retry item carrying ``apply_error``. These items bypass ``create_review`` because
  its the first release rules (exactly one asset, an assignee or team) do not hold for them, and
  they create no schedules (no workflow waits on them).

Malformed events raise so the message is retried and ultimately dead-lettered.
Partial-batch failure is reported via ``report_batch_item_failures``.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import timedelta
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.access import AssetOwnerFacts
from domain.events import ReviewAssetDeleted
from domain.models import CreatedByType, ReviewStatus, TimeoutAction
from domain.services import (
    CreateReviewCommand,
    CreateReviewPorts,
    create_review,
)
from domain.system_queues import IDENTITY_QUEUE_ID, ensure_system_queue

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.request_context import get_request_context
from shared_utilities.time_utils import utc_now

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

TABLE_ENV = "REVIEWS_TABLE_NAME"

# Detail-types this worker handles (cf. ReviewService.ConsumedEvents).
ASSET_MOVED_TO_TRASH = "AssetMovedToTrash"
ASSET_PERMANENTLY_DELETED = "AssetPermanentlyDeleted"
AGENT_HUMAN_REVIEW_NEEDED = "AgentHumanReviewNeeded"
_ASSET_DELETION_TYPES = frozenset({ASSET_MOVED_TO_TRASH, ASSET_PERMANENTLY_DELETED})

# sfn_callback canonical error code (imported lazily to keep the module light).
_ERROR_ASSET_DELETED = "asset_deleted"


# ---------------------------------------------------------------------------
# Creation-service adapters (same ports the API route uses)
# ---------------------------------------------------------------------------


class _Clock:
    """Injected clock so ``create_review`` stays deterministic (adapter)."""

    def now_iso(self) -> str:
        return utc_now().isoformat().replace("+00:00", "Z")

    def plus_hours_iso(self, hours: float) -> str:
        return (utc_now() + timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


class _IdGen:
    """Injected id generator — ``rev_`` prefixed ids (adapter)."""

    def new_review_id(self) -> str:
        return f"rev_{uuid.uuid4().hex}"


class _EventPublisher:
    """EventPort adapter — publishes a domain event dataclass via publish_event."""

    def publish(self, event: object) -> None:
        publish_event(event)


class _TrustingAssetPort:
    """AssetPort for the agent creation trigger.

    The agent that emitted ``AgentHumanReviewNeeded`` already resolved the asset
    inside its own tenant scope, and this worker (unlike the API) is not wired to
    the Assets service. So asset existence is trusted and no self-review owner is
    resolved (an agent is never the asset owner). The API adapter (IMPL-3) does
    the full asset validation for the human/node creation paths.
    """

    def asset_exists(self, tenant_id: str, asset_id: str) -> bool:  # noqa: ARG002
        return True

    def owner_facts(self, tenant_id: str, asset_id: str) -> AssetOwnerFacts:  # noqa: ARG002
        return AssetOwnerFacts()


def _build_create_ports(tenant_id: str) -> CreateReviewPorts:
    """Assemble the creation ports bound to ``tenant_id`` (adapter wiring)."""
    from infra.repositories import ReviewRepository
    from infra.scheduler import ReviewScheduler

    repo = ReviewRepository(os.environ[TABLE_ENV], tenant_id)
    return CreateReviewPorts(
        types=repo,
        queues=repo,
        assets=_TrustingAssetPort(),
        duplicates=repo,
        scheduler=ReviewScheduler(),
        repo=repo,
        events=_EventPublisher(),
        clock=_Clock(),
        ids=_IdGen(),
    )


# ---------------------------------------------------------------------------
# Envelope + payload helpers
# ---------------------------------------------------------------------------


def _first(detail: dict[str, Any], *names: str, default: Any = None) -> Any:
    """Return the first present (non-None) value among ``names`` (snake/camel)."""
    for name in names:
        if name in detail and detail[name] is not None:
            return detail[name]
    return default


def _repo_for(tenant_id: str) -> Any:
    """A ReviewRepository bound to ``tenant_id`` (asset-deletion path)."""
    from infra.repositories import ReviewRepository

    return ReviewRepository(os.environ[TABLE_ENV], tenant_id)


def _bind_tenant_context(tenant_id: str, detail: dict[str, Any]) -> None:
    """Bind ``tenant_id`` (+ correlation) onto the request context so published
    events carry a ``tenant_id`` envelope field (publish_event reads the ctx)."""
    ctx = get_request_context()
    ctx.tenant_id = tenant_id
    correlation = _first(detail, "correlation_id", "correlationId")
    if correlation:
        ctx.correlation_id = correlation


# ---------------------------------------------------------------------------
# Branch: asset deletion
# ---------------------------------------------------------------------------


def _handle_asset_deleted(tenant_id: str, detail: dict[str, Any]) -> None:
    """Cancel every active review referencing a deleted asset."""
    from infra import sfn_callback
    from infra.scheduler import ReviewScheduler

    asset_id = _first(detail, "asset_id", "assetId")
    if not asset_id:
        raise ValueError("asset-deletion event missing asset_id")

    repo = _repo_for(tenant_id)
    scheduler = ReviewScheduler()
    now_iso = utc_now().isoformat().replace("+00:00", "Z")

    reviews = repo.find_reviews_referencing_asset(asset_id)
    cancelled = 0
    for review in reviews:
        # The GSI4 hydration lags, and any unrelated write (a tick, a first annotation)
        # bumps the version. Start from a consistent read and retry a lost race; only a
        # review that is already closed is skipped.
        from domain.state_machine import TransitionResult

        result, review = repo.transition_with_retry(
            review,
            new_status=ReviewStatus.CANCELLED,
            now_iso=now_iso,
            extra_attrs={"cancel_reason": _ERROR_ASSET_DELETED},
        )
        if result is TransitionResult.VERSION_MOVED:
            # Still open after every retry: fail the message so the queue redelivers it.
            raise RuntimeError(f"review {review.review_id} kept moving; retry the deletion")
        if result is not TransitionResult.APPLIED:
            continue
        cancelled += 1

        # Workflow-triggered reviews resume the paused execution down its error
        # path (annotations are preserved for audit — never deleted).
        sfn_callback.send_failure(
            review,
            error=_ERROR_ASSET_DELETED,
            cause="the reviewed asset was deleted",
            stamper=repo,
        )

        # Both per-review schedules are stale now — delete them.
        scheduler.delete_both(review_id=review.review_id, tenant_id=review.tenant_id)

        publish_event(ReviewAssetDeleted(review_id=review.review_id, asset_id=asset_id))

    logger.info(
        "Processed asset deletion",
        extra={"asset_id": asset_id, "reviews_seen": len(reviews), "cancelled": cancelled},
    )


# ---------------------------------------------------------------------------
# Branch: agent-triggered creation
# ---------------------------------------------------------------------------


def _command_from_agent_event(detail: dict[str, Any]) -> CreateReviewCommand:
    """Map an ``AgentHumanReviewNeeded`` detail to a creation command.

    Required: at least one asset id and a review type id, plus an assignee or a
    team. Missing → ``ValueError`` (malformed → retry/DLQ). Attribution is
    ``createdByType=agent`` with ``agentId``/``agentExecutionId`` and the
    triggering user in ``onBehalfOf``; the agent context payload is preserved as
    the reviewer-facing instructions.
    """
    from domain.models import ReviewAsset

    asset_ids = _first(detail, "asset_ids", "assetIds")
    if not asset_ids:
        single = _first(detail, "asset_id", "assetId")
        asset_ids = [single] if single else []
    if not asset_ids:
        raise ValueError("AgentHumanReviewNeeded missing asset id(s)")

    type_id = _first(detail, "type_id", "typeId", "review_type", "reviewType")
    if not type_id:
        raise ValueError("AgentHumanReviewNeeded missing type_id")

    # The queue the review goes to; without one the review type's default, then General.
    # Assignees are optional: with none the review waits in its queue for a member.
    queue_id = _first(detail, "queue_id", "queueId")
    assignees = _first(detail, "assignees", "suggested_assignees", default=None)
    suggested = _first(detail, "suggested_assignee", "suggestedAssignee")
    if assignees is None:
        assignees = [suggested] if suggested else []

    # Agent context payload preserved for the reviewer. Accept a string
    # or a structured object (serialized) as instructions.
    context = _first(
        detail, "agent_context", "agentContext", "verdict_feedback", "instructions", default=""
    )
    if not isinstance(context, str):
        context = json.dumps(context, default=str)

    return CreateReviewCommand(
        title=_first(detail, "title", default="Agent-requested review"),
        type_id=type_id,
        assets=[ReviewAsset(asset_id=a) for a in asset_ids],
        queue_id=queue_id,
        assignees=list(assignees),
        instructions=context,
        timeout_action=TimeoutAction.FAIL,
        created_by=_first(detail, "agent_id", "agentId", default=""),
        created_by_type=CreatedByType.AGENT,
        on_behalf_of=_first(detail, "on_behalf_of", "onBehalfOf", "performed_by", "performedBy"),
        agent_id=_first(detail, "agent_id", "agentId"),
        agent_execution_id=_first(
            detail, "agent_execution_id", "agentExecutionId", "invocation_id", "invocationId"
        ),
    )


def _handle_agent_review_needed(tenant_id: str, detail: dict[str, Any]) -> None:
    """Create a review through the single creation service."""
    cmd = _command_from_agent_event(detail)
    ports = _build_create_ports(tenant_id)
    review = create_review(tenant_id, cmd, ports)
    # Announce where it landed, as POST /reviews does (agent reviews used to notify nobody).
    from domain.events import ReviewAssigned, ReviewQueued

    if review.assignees:
        ports.events.publish(
            ReviewAssigned(
                review_id=review.review_id,
                title=review.title,
                queue_id=review.queue_id,
                assignees=list(review.assignees),
            )
        )
    else:
        ports.events.publish(
            ReviewQueued(
                review_id=review.review_id,
                queue_id=review.queue_id,
                title=review.title,
                priority=review.priority.value,
                due_at=review.due_at,
                notify_user_ids=[
                    m.member_id
                    for m in ports.queues.list_queue_members(tenant_id, review.queue_id)
                    if m.kind.value == "user"
                ],
            )
        )
    logger.info(
        "Created agent-triggered review",
        extra={"review_id": review.review_id, "agent_execution_id": review.agent_execution_id},
    )


# ---------------------------------------------------------------------------
# Branch: identity proposals (person-faces)
# ---------------------------------------------------------------------------

#: Every item lives under one namespace, so the id of a (tenant, kind, proposal) is
#: stable across redeliveries and across the sweeper's republish (pass 8).
_PROPOSAL_NAMESPACE = uuid.UUID("5d6f0a4e-8f0b-4b8e-9a51-6a1d2c7e3f10")

#: The system review type every identity proposal item uses (``SYSTEM_TYPES``).
IDENTITY_TYPE_ID = "identity"

#: Close outcomes the entities domain sends, mapped to the item's cancel reason.
_CLOSE_REASONS = {"purged": "purged", "subject_erased": "subject_erased"}

#: A runaway guard on the retry chain a close follows (retries are created one per apply
#: failure, so a real chain is a handful long); reaching it is logged at ERROR.
_MAX_RETRY_CHAIN = 1000


def proposal_review_id(tenant_id: str, proposal_kind: str, proposal_id: str) -> str:
    """``rev_`` + ``uuid5(tenant, kind, proposal)``: a duplicate event writes nothing."""
    name = f"{tenant_id}|{proposal_kind}|{proposal_id}"
    return f"rev_{uuid.uuid5(_PROPOSAL_NAMESPACE, name).hex}"


def _retry_review_id(review_id: str) -> str:
    return f"rev_{uuid.uuid5(_PROPOSAL_NAMESPACE, f'retry|{review_id}').hex}"


def _proposal_title(payload: Any) -> str:
    names = [s.name for s in payload.subjects if s.name]
    label = " / ".join(names[:2]) if names else payload.proposal_id
    return f"Person identity · {payload.proposal_kind.value} · {label}"[:255]


def _proposal_review(
    tenant_id: str,
    review_id: str,
    payload: Any,
) -> Any:
    """The ``identity.proposal`` review for *payload* (zero or one evidence asset)."""
    from domain.identity import ReviewPurpose
    from domain.models import Review, ReviewAsset

    now = _Clock().now_iso()
    asset_id = next((e.asset_id for e in payload.evidence if e.asset_id), None)
    return Review(
        review_id=review_id,
        tenant_id=tenant_id,
        title=_proposal_title(payload),
        type_id=IDENTITY_TYPE_ID,
        purpose=ReviewPurpose.IDENTITY_PROPOSAL,
        identity_proposal=payload,
        assets=[ReviewAsset(asset_id=asset_id)] if asset_id else [],
        # The Identity queue assigns nobody: a member claims the item, and an admin can
        # assign it.
        queue_id=IDENTITY_QUEUE_ID,
        assignees=[],
        due_at=_Clock().plus_hours_iso(168.0),
        sla_hours=168.0,
        timeout_action=TimeoutAction.FAIL,
        version=1,
        created_by="entities",
        created_by_type=CreatedByType.WORKFLOW,
        created_at=now,
        updated_at=now,
    )


def _put_proposal_review(repo: Any, review: Any) -> bool:
    """Conditional create; ``False`` when the item already exists (redelivery)."""
    # A fresh tenant has no Identity queue until something writes it.
    ensure_system_queue(repo, review.tenant_id, review.queue_id, review.created_at)
    try:
        repo.create_review(review)
    except Exception as exc:  # noqa: BLE001 - only the conditional failure is a no-op
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        reasons = getattr(exc, "response", {}).get("CancellationReasons") or []
        if code == "ConditionalCheckFailedException" or any(
            (r or {}).get("Code") == "ConditionalCheckFailed" for r in reasons
        ):
            return False
        raise
    return True


def _handle_identity_proposal_opened(tenant_id: str, detail: dict[str, Any]) -> None:
    """Create one ``identity.proposal`` item per (tenant, kind, proposal id)."""
    from domain.events import review_created_event
    from domain.identity import IdentityProposalPayload

    kind = _first(detail, "proposal_kind", "proposalKind")
    proposal_id = _first(detail, "proposal_id", "proposalId")
    if not kind or not proposal_id:
        raise ValueError("IdentityProposalOpened missing proposal_kind or proposal_id")
    # allowed_decisions is computed here from the row shape, never taken from the
    # event, so the screen and the decision route apply one rule.
    payload = IdentityProposalPayload(
        proposal_id=proposal_id,
        proposal_kind=kind,
        subjects=list(_first(detail, "subjects", default=[]) or []),
        score=_first(detail, "score"),
        evidence=list(_first(detail, "evidence", default=[]) or []),
        context=dict(_first(detail, "context", default={}) or {}),
    )
    review_id = proposal_review_id(tenant_id, payload.proposal_kind.value, proposal_id)
    review = _proposal_review(tenant_id, review_id, payload)
    created = _put_proposal_review(_repo_for(tenant_id), review)
    refreshed = False
    if created:
        publish_event(review_created_event(review))
    else:
        refreshed = _refresh_proposal_evidence(tenant_id, review_id, payload)
    logger.info(
        "Identity proposal item",
        extra={
            "review_id": review_id,
            "proposal_kind": payload.proposal_kind.value,
            "review_created": created,
            "evidence_refreshed": refreshed,
        },
    )


def _refresh_proposal_evidence(tenant_id: str, review_id: str, payload: Any) -> bool:
    """A repeated ``IdentityProposalOpened`` carrying a newer ``context.agreement_rev``
    (a ``name.variant`` proposal that gained a card and biometric agreement)
    replaces the evidence and context of every open item of the proposal (the root and any
    retry item). An event without ``agreement_rev`` (a redelivery, sweeper pass 8) changes
    nothing, and the repository's condition refuses an older revision and a decided item.

    The snapshot is first kept on the root (``identity_proposal_latest``), separately from
    its payload, and only then are the items walked: a retry item created after this walk
    (an apply failure on a decided root) takes the snapshot when it is created
    (:func:`_apply_latest_snapshot`), so either order of the two events converges.
    """
    try:
        rev = int(payload.context.get("agreement_rev") or 0)
    except (TypeError, ValueError):
        return False
    if rev <= 0:
        return False
    repo = _repo_for(tenant_id)
    evidence = [e.model_dump(mode="json", exclude_none=True) for e in payload.evidence]
    repo.put_latest_identity_snapshot(
        review_id, evidence=evidence, context=payload.context, rev=rev
    )
    changed = False
    item_id: str | None = review_id
    for _ in range(_MAX_RETRY_CHAIN):
        if item_id is None:
            break
        if repo.refresh_identity_proposal_evidence(
            item_id, evidence=evidence, context=payload.context, rev=rev
        ):
            changed = True
        nxt = _retry_review_id(item_id)
        item_id = nxt if repo.get_review(nxt) is not None else None
    return changed


def _apply_latest_snapshot(repo: Any, tenant_id: str, payload: Any, item_id: str) -> None:
    """Bring a just-created retry item to the proposal's newest snapshot, if any is newer."""
    root_id = proposal_review_id(tenant_id, payload.proposal_kind.value, payload.proposal_id)
    snapshot = repo.get_latest_identity_snapshot(root_id)
    if not snapshot:
        return
    try:
        rev = int(snapshot.get("rev") or 0)
    except (TypeError, ValueError):
        return
    if rev > 0:
        repo.refresh_identity_proposal_evidence(
            item_id,
            evidence=list(snapshot.get("evidence") or []),
            context=dict(snapshot.get("context") or {}),
            rev=rev,
        )


def _cancel_proposal_review(repo: Any, review: Any, *, reason: str, **payload_update: Any) -> bool:
    """Cancel an open proposal item and record why on its payload."""
    from domain.state_machine import TransitionResult

    payload = review.identity_proposal.model_copy(update=payload_update)
    result, _ = repo.transition_with_retry(
        review,
        new_status=ReviewStatus.CANCELLED,
        now_iso=_Clock().now_iso(),
        extra_attrs={
            "cancel_reason": reason,
            "identity_proposal": payload.model_dump(mode="json", exclude_none=True),
        },
    )
    if result is TransitionResult.VERSION_MOVED:
        raise RuntimeError(f"review {review.review_id} kept moving; retry the close")
    return result is TransitionResult.APPLIED


def _handle_identity_proposal_closed(tenant_id: str, detail: dict[str, Any]) -> None:
    """Record the close on every item of the proposal and cancel the open ones.

    The root item and each retry item opened after an apply failure (each retry's id is
    derived from the review it replaced) are walked one at a time: a decided item keeps
    its decision and gains ``outcome``, an open one is cancelled. Marking an item before
    reading its retry is what lets a late ``IdentityProposalApplyFailed`` see the close
    (it re-reads the failed item after creating a retry). A close that arrives before
    the open (EventBridge does not order them) writes the root as a cancelled tombstone,
    so the later ``IdentityProposalOpened``'s conditional create is a no-op.
    """
    from domain.identity import IdentityProposalPayload
    from domain.state_machine import is_decision_finalizing

    kind = _first(detail, "proposal_kind", "proposalKind")
    proposal_id = _first(detail, "proposal_id", "proposalId")
    if not kind or not proposal_id:
        raise ValueError("IdentityProposalClosed missing proposal_kind or proposal_id")
    outcome = str(_first(detail, "outcome", default="") or "")
    reason = _CLOSE_REASONS.get(outcome, "decided_elsewhere")
    repo = _repo_for(tenant_id)
    root_id = proposal_review_id(tenant_id, kind, proposal_id)
    review = repo.get_review(root_id)
    if review is None:
        payload = IdentityProposalPayload(proposal_id=proposal_id, proposal_kind=kind)
        tombstone = _proposal_review(tenant_id, root_id, payload)
        if _put_proposal_review(repo, tombstone):
            logger.info(
                "Identity proposal closed before it was opened; wrote a cancelled item",
                extra={"review_id": root_id, "kind": kind},
            )
        review = repo.get_review(root_id)
    if review is None or review.identity_proposal is None:
        return

    walked = 0
    item: Any = review
    while item is not None and item.identity_proposal is not None:
        if is_decision_finalizing(item.status):
            if not item.identity_proposal.outcome:
                repo.set_identity_proposal_fields(item.review_id, outcome=outcome or reason)
        elif _cancel_proposal_review(repo, item, reason=reason, outcome=outcome or reason):
            from domain.events import ReviewCancelled

            publish_event(ReviewCancelled(review_id=item.review_id, reason=reason))
        walked += 1
        if walked >= _MAX_RETRY_CHAIN:
            logger.error(
                "Identity proposal retry chain is implausibly long; stopped walking it",
                extra={"review_id": root_id, "walked": walked},
            )
            return
        item = repo.get_review(_retry_review_id(item.review_id))


def _handle_identity_proposal_apply_failed(tenant_id: str, detail: dict[str, Any]) -> None:
    """``proposal_gone`` closes the item; any other refusal re-opens it as a retry item.

    A decided review is terminal, so "re-open" is a new item for the same
    proposal (id derived from the failed review) carrying ``apply_error`` and
    ``retry_of``; the failed review keeps its decision and gains ``apply_error``. No retry
    is opened for a proposal that has closed (the failed item carries ``outcome``), and a
    retry created while a close was being recorded is cancelled again.
    """
    from domain.events import ReviewCancelled, review_created_event

    review_id = _first(detail, "review_id", "reviewId")
    reason = str(_first(detail, "reason", default="") or "apply_failed")
    if not review_id:
        raise ValueError("IdentityProposalApplyFailed missing review_id")
    repo = _repo_for(tenant_id)
    review = repo.get_review(review_id)
    if review is None or review.identity_proposal is None:
        logger.warning("ApplyFailed for an unknown identity item", extra={"review_id": review_id})
        return
    repo.set_identity_proposal_fields(review_id, apply_error=reason)
    if reason == "proposal_gone":
        from domain.state_machine import is_decision_finalizing

        if not is_decision_finalizing(review.status):
            _cancel_proposal_review(
                repo, review, reason="proposal_gone", apply_error=reason, outcome="proposal_gone"
            )
        return
    retry_id = _retry_review_id(review_id)
    retry: Any = None
    created = False
    if not review.identity_proposal.outcome:
        payload = review.identity_proposal.model_copy(
            update={"apply_error": reason, "retry_of": review_id, "outcome": None}
        )
        retry = _proposal_review(tenant_id, retry_id, payload)
        created = _put_proposal_review(repo, retry)
        # The failed review's payload may predate agreements recorded since: read
        # the root's newest snapshot after the create, so a refresh that ran before or
        # during it still reaches the retry.
        _apply_latest_snapshot(repo, tenant_id, payload, retry_id)
    # Whether this delivery created the retry or an earlier one did (a redelivery after a
    # failure below): a close may have marked the failed item after the read above and
    # past the point where it would have found the retry, so read both again.
    latest = repo.get_review(review_id)
    closed = latest.identity_proposal.outcome if latest and latest.identity_proposal else ""
    if closed:
        existing = repo.get_review(retry_id)
        if existing is not None and existing.identity_proposal is not None:
            from domain.state_machine import is_decision_finalizing

            if not is_decision_finalizing(existing.status):
                cancel_reason = _CLOSE_REASONS.get(closed, "decided_elsewhere")
                if _cancel_proposal_review(repo, existing, reason=cancel_reason, outcome=closed):
                    publish_event(
                        ReviewCancelled(review_id=existing.review_id, reason=cancel_reason)
                    )
        logger.info(
            "Apply failed for a proposal that has closed; no open retry item",
            extra={"review_id": review_id, "outcome": closed},
        )
        return
    if created:
        publish_event(review_created_event(retry))


_IDENTITY_PROPOSAL_HANDLERS = {
    "IdentityProposalOpened": _handle_identity_proposal_opened,
    "IdentityProposalClosed": _handle_identity_proposal_closed,
    "IdentityProposalApplyFailed": _handle_identity_proposal_apply_failed,
}


# ---------------------------------------------------------------------------
# Record + batch handling
# ---------------------------------------------------------------------------


def record_handler(record: SQSRecord) -> None:
    """Process one SQS record carrying an EventBridge envelope (branch on type)."""
    envelope = json.loads(record.body)
    detail_type = envelope.get("detail-type") or envelope.get("detailType")
    detail = envelope.get("detail") or {}
    if not isinstance(detail, dict):
        raise ValueError(f"malformed event detail for {detail_type!r}")

    tenant_id = detail.get("tenant_id") or detail.get("tenantId")
    if not tenant_id:
        raise ValueError(f"missing tenant_id in event detail (detail-type={detail_type!r})")

    _bind_tenant_context(tenant_id, detail)

    if detail_type in _ASSET_DELETION_TYPES:
        _handle_asset_deleted(tenant_id, detail)
    elif detail_type == AGENT_HUMAN_REVIEW_NEEDED:
        _handle_agent_review_needed(tenant_id, detail)
    elif detail_type in _IDENTITY_PROPOSAL_HANDLERS:
        _IDENTITY_PROPOSAL_HANDLERS[detail_type](tenant_id, detail)
    else:
        # An unexpected detail-type reached the queue (rule misconfiguration).
        # Raise so it is retried/dead-lettered rather than silently dropped.
        raise ValueError(f"unhandled detail-type {detail_type!r}")


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """SQS batch handler — asset deletion + agent creation (report failures)."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
