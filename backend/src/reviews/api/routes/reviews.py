"""Review CRUD + lifecycle routes.

POST/GET/GET{id}/PUT/DELETE /reviews plus reassign, skip, resubmit. Creation is
the single sequence via ``domain.services.create_review``; the same route
serves users and node service principals. Store routing is static:
GET list is projection-backed, single-item reads/writes are DynamoDB.
"""

from __future__ import annotations

from typing import Any

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]

import deps
import service
from aws_lambda_powertools import Logger
from domain import access
from domain.access import PERM_ADMIN
from domain.capabilities import claim_capability, release_capability, viewer_capabilities
from domain.errors import (
    ClaimTakenError,
    DuplicateReviewError,
    ForbiddenReviewError,
    InvalidTransitionError,
    LimitExceededError,
    NotAssignedError,
    QueueNotFoundError,
    ReviewClosedError,
    ReviewValidationError,
    SelfReviewForbiddenError,
    StaleWriteError,
)
from domain.events import (
    ReviewAssigned,
    ReviewClaimed,
    ReviewMoved,
    ReviewQueued,
    ReviewReassigned,
    ReviewReleased,
)
from domain.identity import (
    PROPOSAL_GROUPS,
    IdentityMergePayload,
    IdentityNamingPayload,
    ProposalKind,
    ReviewPurpose,
)
from domain.models import (
    DEFAULT_CLAIM_LEASE_MINUTES,
    CreatedByType,
    FilterAssignee,
    Priority,
    ReviewAsset,
    ReviewMode,
    ReviewStatus,
    RowState,
    TimeoutAction,
)
from domain.services import CreateReviewCommand, create_review, timeout_for
from domain.state_machine import is_terminal
from domain.system_queues import ensure_system_queue
from domain.system_types import IDENTITY_TYPE_ID
from infra import search_gateway, sfn_callback
from routes import identity as identity_routes

from models import (
    CancelReviewRequest,
    CreateReviewRequest,
    MoveRequest,
    ReassignRequest,
    ResubmitRequest,
    SkipRequest,
    UpdateChecklistRequest,
    UpdateReviewRequest,
)
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)

#: The ``include`` value that asks the identity listing for its family counts.
INCLUDE_PROPOSAL_GROUPS = "proposalGroups"

#: The listing's ``assignee`` values: the caller's open reviews, or the open reviews
#: nobody holds. Both are the saved filter's assignee rules (open statuses only).
ASSIGNEE_ME = FilterAssignee.ME.value
ASSIGNEE_UNASSIGNED = FilterAssignee.UNASSIGNED.value
LIST_ASSIGNEES: tuple[str, ...] = (ASSIGNEE_ME, ASSIGNEE_UNASSIGNED)


def _list_statuses(raw: str | None) -> list[str]:
    """The listing's ``status``: one status or a comma-separated list of them.

    A closed set, so an unknown status is a validation error rather than an empty page.
    """
    statuses = [s.strip() for s in (raw or "").split(",") if s.strip()]
    known = {s.value for s in ReviewStatus}
    unknown = [s for s in statuses if s not in known]
    if unknown:
        raise ReviewValidationError(
            f"status {unknown[0]!r} is not one of {', '.join(sorted(known))}",
            field="status",
        )
    return statuses


PERM_CREATE = "reviews:create"
PERM_READ = "reviews:read"
PERM_LIST = "reviews:list"
PERM_UPDATE = "reviews:update"
PERM_DELETE = "reviews:delete"
PERM_ASSIGN = "reviews:assign"
PERM_DECIDE = "reviews:decide"
#: Identity reviews (naming, merge) are opened by pipelines or by people who may edit
#: entities directly.
PERM_ENTITY_EDIT = "entities:update"


def _require(ctx, permission: str) -> None:
    if not ctx.has_permission(permission):
        raise ForbiddenReviewError(f"Missing permission: {permission}")


# ---------------------------------------------------------------------------
# POST /reviews — create (single path; node retry semantics)
# ---------------------------------------------------------------------------


@app.post("/reviews")
@tracer.capture_method
def create() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_CREATE)
    body = parse_request_body(app, CreateReviewRequest)

    is_service = ctx.is_service
    # Workflow and agent provenance is the service's to state. From a user it
    # forged machine attribution (and dropped the real creator), let a user pre-empt a
    # pipeline's gate with a duplicate, or plant a step token every decision then failed
    # to deliver.
    if not is_service:
        forged = [
            name
            for name, value in (
                ("workflowExecutionId", body.workflow_execution_id),
                ("stepToken", body.step_token),
                ("pipelineId", body.pipeline_id),
                ("agentId", body.agent_id),
                ("agentExecutionId", body.agent_execution_id),
            )
            if value
        ]
        if forged:
            raise ForbiddenReviewError(
                f"{', '.join(forged)} may only be set by a pipeline or agent service principal"
            )
    # Attribution. Service principals map to workflow/agent/system.
    if body.workflow_execution_id:
        created_by_type = CreatedByType.WORKFLOW
        created_by = f"service:workflow:{body.pipeline_id or ctx.principal_id or 'pipeline'}"
    elif body.agent_id:
        created_by_type = CreatedByType.AGENT
        created_by = f"service:agent:{body.agent_id}"
    elif is_service:
        created_by_type = CreatedByType.SYSTEM
        created_by = f"service:{ctx.principal_id or 'system'}"
    else:
        created_by_type = CreatedByType.USER
        created_by = ctx.user_id

    assets = [ReviewAsset.model_validate(a.model_dump(exclude_none=True)) for a in body.assets]

    # Typed identity payload (PersonaIdentity). Parsed here rather than declared as
    # a typed request field because the payload models are domain ``InternalModel``s
    # (snake_case, no alias translation) while the wire is camelCase — the same
    # conversion the decision path does, in the same place, for the same reason.
    purpose = ReviewPurpose(body.purpose) if body.purpose else ReviewPurpose.GENERIC
    if purpose != ReviewPurpose.GENERIC and not (
        is_service or ctx.has_permission(PERM_ENTITY_EDIT)
    ):
        # An identity review is governance evidence: deciding it names a person or
        # suppresses a match. Only pipelines and people who may edit entities directly
        # may open one.
        raise ForbiddenReviewError(
            f"Creating a {purpose.value} review requires the {PERM_ENTITY_EDIT} permission"
        )
    identity_naming = (
        IdentityNamingPayload.model_validate(identity_routes.snake_case_keys(body.identity_naming))
        if body.identity_naming
        else None
    )
    identity_merge = (
        IdentityMergePayload.model_validate(identity_routes.snake_case_keys(body.identity_merge))
        if body.identity_merge
        else None
    )
    # identity.merge is the first real consumer of the reserved comparison mode, so it
    # supplies the mode rather than leaving the caller to remember. Every other purpose
    # keeps the SINGLE default, which is what the first-release one-asset rule assumed.
    mode = ReviewMode(body.mode) if body.mode else None
    if purpose == ReviewPurpose.IDENTITY_MERGE and mode is None:
        mode = ReviewMode.COMPARISON

    cmd = CreateReviewCommand(
        title=body.title,
        type_id=body.type_id,
        assets=assets,
        queue_id=body.queue_id,
        assignees=list(body.assignees),
        overdue_grace_hours=body.overdue_grace_hours,
        priority=Priority(body.priority) if body.priority else None,
        due_at=body.due_at,
        instructions=body.instructions,
        timeout_action=TimeoutAction(body.timeout_action),
        allow_duplicate=body.allow_duplicate,
        created_by=created_by,
        created_by_type=created_by_type,
        on_behalf_of=body.on_behalf_of,
        workflow_execution_id=body.workflow_execution_id,
        step_token=body.step_token,
        pipeline_id=body.pipeline_id,
        agent_id=body.agent_id,
        agent_execution_id=body.agent_execution_id,
        purpose=purpose,
        identity_naming=identity_naming,
        identity_merge=identity_merge,
        mode=mode,
    )

    repo = deps.get_repository()
    ports = deps.build_create_ports(repo)
    try:
        review = create_review(ctx.tenant_id, cmd, ports)
    except DuplicateReviewError as exc:
        # node retry: a workflowExecutionId collision whose STORED token
        # matches the token this caller sent is treated as SUCCESS (idempotent
        # re-drive), not an error. The comparison reads the existing review from
        # the repo — tokens never ride in error details.
        details = exc.details or {}
        if body.workflow_execution_id and body.step_token:
            for existing_id in details.get("reviewIds") or []:
                existing = repo.get_review(existing_id)
                if (
                    existing is not None
                    and existing.workflow_execution_id == body.workflow_execution_id
                    and existing.step_token == body.step_token
                ):
                    return json_response(service.review_to_response(existing), status_code=201)
        raise

    publish_arrival(review)
    return json_response(service.review_to_response(review), status_code=201)


# ---------------------------------------------------------------------------
# GET /reviews — list (projection-backed)
# ---------------------------------------------------------------------------


@app.get("/reviews")
@tracer.capture_method
def list_reviews() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_LIST)
    params = app.current_event.query_string_parameters or {}

    requested_by = params.get("requestedBy") or params.get("requested_by")
    resolved_requested_by = None
    if requested_by == "me":
        resolved_requested_by = ctx.user_id
    elif requested_by:
        # requestedBy={userId} is admin-only.
        if not ctx.has_permission(PERM_ADMIN):
            raise ForbiddenReviewError("requestedBy={userId} requires reviews:admin")
        resolved_requested_by = requested_by

    proposal_kind = params.get("proposalKind") or params.get("proposal_kind")
    if proposal_kind and proposal_kind not in {k.value for k in ProposalKind}:
        # A closed set, so a typo is a 400 rather than an empty page.
        raise ReviewValidationError(
            f"proposalKind {proposal_kind!r} is not one of "
            f"{', '.join(k.value for k in ProposalKind)}",
            field="proposalKind",
        )
    proposal_group = params.get("proposalGroup")
    if proposal_group and proposal_group not in PROPOSAL_GROUPS:
        raise ReviewValidationError(
            f"proposalGroup {proposal_group!r} is not one of {', '.join(PROPOSAL_GROUPS)}",
            field="proposalGroup",
        )
    assignee = params.get("assignee") or None
    if assignee and assignee not in LIST_ASSIGNEES:
        raise ReviewValidationError(
            f"assignee {assignee!r} is not one of {', '.join(LIST_ASSIGNEES)}",
            field="assignee",
        )
    request_filters = {
        "statuses": _list_statuses(params.get("status")),
        # `me` is the caller, resolved here so the gateway never reads the context for it.
        "assignee_user": ctx.user_id if assignee == ASSIGNEE_ME else None,
        "unassigned": assignee == ASSIGNEE_UNASSIGNED,
        "type_id": params.get("type") or params.get("typeId"),
        "priority": params.get("priority"),
        "asset_id": params.get("assetId") or params.get("asset_id"),
        "requested_by": resolved_requested_by,
        "queue_id": params.get("queueId") or params.get("queue_id"),
        "proposal_kind": proposal_kind or None,
        "proposal_group": proposal_group or None,
    }
    page_size = parse_page_size(params, "pageSize", "page_size", default=20, maximum=100)
    repo = deps.get_repository()
    member_queues = [] if access.is_admin(ctx) else service.member_queue_ids(repo, ctx)
    result = search_gateway.search_reviews(
        ctx,
        member_queue_ids=member_queues,
        request_filters=request_filters,
        page_size=page_size,
        cursor=params.get("cursor"),
        free_text=params.get("q") or params.get("search"),
    )
    # meta.summary for the requestedBy view (stats tiles) — same
    # source (projection) and scope as the listing, advisory on outage.
    summary: dict[str, int] | None = None
    if resolved_requested_by:
        try:
            summary = search_gateway.summary(
                ctx, member_queue_ids=member_queues, requested_by=resolved_requested_by
            )
        except Exception as exc:  # SearchUnavailableError — summary is advisory
            logger.warning("List summary unavailable", extra={"error": str(exc)})
    # meta.proposalGroups for the identity listing (the family chips): same source and
    # scope as the listing, advisory on outage. Only when asked for
    # (`include=proposalGroups`): it is one more aggregation, and a reader paging the
    # list does not need it again on every page.
    extra_meta: dict[str, Any] | None = None
    wants_groups = INCLUDE_PROPOSAL_GROUPS in (params.get("include") or "").split(",")
    if wants_groups and request_filters["type_id"] == IDENTITY_TYPE_ID:
        try:
            extra_meta = {
                "proposal_groups": search_gateway.proposal_group_counts(
                    ctx, member_queue_ids=member_queues, request_filters=request_filters
                )
            }
        except Exception as exc:  # SearchUnavailableError — the counts are advisory
            logger.warning("Proposal group counts unavailable", extra={"error": str(exc)})
    return paginated_response(
        service.with_review_id(result["items"]),
        next_cursor=result.get("next_cursor"),
        page_size=page_size,
        preserve_keys=frozenset({"subject_states", "timeRange"}),
        summary=summary,
        extra_meta=extra_meta,
    )


# ---------------------------------------------------------------------------
# GET /reviews/{id} — single item (DynamoDB)
# ---------------------------------------------------------------------------


@app.get("/reviews/<review_id>")
@tracer.capture_method
def get_review(review_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if ctx.is_service:
        # person-faces a service principal whose X-Source-Service holds
        # reviews:read (e.g. entities-identity-review-apply, which re-reads a decided
        # identity item before applying it) reads a review of the tenant in its
        # service-caller proof. The repository is bound to that tenant, so another
        # tenant's review is a 404. No participation or owner check, and owner facts are
        # never computed; it can never decide, comment or annotate.
        service.require_service_read(ctx)
        return json_response(
            service.review_to_response(review, decisions=repo.list_decisions(review_id))
        )
    owner_facts = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )
    member = service.require_read(ctx, review, owner_facts=owner_facts, repo=repo)
    # Detail read includes revision history + change requests (PRD API surface) — the workspace history panel and the requester loop read them.
    response = service.review_to_response(
        review,
        change_requests=repo.list_change_requests(review_id),
        decisions=repo.list_decisions(review_id),
    )
    # The caller's own capabilities, from the same predicates the action routes enforce,
    # so the workspace can disable what this caller cannot do and say why.
    response.viewer = viewer_capabilities(ctx, review, owner_facts=owner_facts, queue_member=member)
    return json_response(response)


# ---------------------------------------------------------------------------
# PUT /reviews/{id} — metadata update (schedule replace on dueAt)
# ---------------------------------------------------------------------------


@app.put("/reviews/<review_id>")
@tracer.capture_method
def update_review(review_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_UPDATE)
    body = parse_request_body(app, UpdateReviewRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    # The request belongs to whoever made it: any reviews:update holder could
    # rewrite the title, instructions, priority or deadline of any review, pipeline
    # gates included.
    if not (access.is_creator(ctx, review) or access.is_admin(ctx)):
        raise ForbiddenReviewError("Only the requester or reviews:admin may edit this review")
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot update a review in a terminal state")

    attrs: dict[str, Any] = {}
    if body.title is not None:
        attrs["title"] = body.title
    if body.instructions is not None:
        attrs["instructions"] = body.instructions
    if body.priority is not None:
        attrs["priority"] = Priority(body.priority).value
    due_changed = body.due_at is not None and body.due_at != review.due_at
    if body.due_at is not None:
        if deps.parse_iso(body.due_at) <= deps.parse_iso(deps.clock().now_iso()):
            raise ReviewValidationError("dueAt must be in the future", field="dueAt")
        attrs["due_at"] = body.due_at
        # The timeout follows the deadline plus the review's overdue grace.
        attrs["timeout_at"] = timeout_for(body.due_at, review.overdue_grace_hours)

    if not attrs:
        return json_response(service.review_to_response(review))

    # Schedule-first, as on create: replace both schedules (new fencing refs),
    # then write the new dates AND those refs in ONE version-guarded update. Storing the
    # refs is what lets the replacement schedules fire at all. A lost race has
    # already overwritten the live schedules, so the loser restores the winner's.
    # A new deadline starts a fresh SLA: a breach recorded against the old one would keep
    # the review flagged overdue and stop the new schedule from ever announcing a breach
    # (mark_sla_breached fires once per sla_breached_at). Same reset as resubmit.
    if due_changed:
        attrs["is_overdue"] = False
    try:
        if due_changed and body.due_at:
            timeout_ref, sla_ref = deps.get_scheduler().replace_both(
                tenant_id=ctx.tenant_id,
                review_id=review_id,
                timeout_at=attrs["timeout_at"],
                due_at=body.due_at,
            )
            attrs["timeout_schedule_ref"] = timeout_ref
            attrs["sla_schedule_ref"] = sla_ref
        applied = repo.update_review_metadata(
            review_id,
            expected_version=review.version,
            attrs=attrs,
            now_iso=deps.clock().now_iso(),
            remove=("sla_breached_at",) if due_changed else (),
        )
    except Exception:
        # A partial replacement (timeout replaced, SLA failed) or a failed write leaves
        # live schedules carrying refs nobody stored. Put back the stored ones.
        if due_changed:
            _restore_schedules(repo, review_id)
        raise
    if not applied:
        if due_changed:
            _restore_schedules(repo, review_id)
        raise ReviewClosedError("Review was modified concurrently; retry")

    # A priority/due-date change rewrites the open rows' GSI2 sort key.
    updated = service.load_review(repo, review_id)
    if body.priority is not None or due_changed:
        for row in repo.list_assignment_rows(review_id):
            if row.is_open:
                repo.rewrite_row_gsi2(updated, row)

    deps.EventPublisher().publish(_review_updated_event(updated))
    return json_response(service.review_to_response(updated))


# ---------------------------------------------------------------------------
# DELETE /reviews/{id} — cancel (creator-or-reviews:delete)
# ---------------------------------------------------------------------------


@app.delete("/reviews/<review_id>")
@tracer.capture_method
def cancel_review(review_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)

    # Creator may cancel own non-terminal review; reviews:delete cancels any.
    # Workflow/agent reviews' "creator" is a service principal, never a human —
    # so is_creator is naturally false for those: they need delete.
    if not (access.is_creator(ctx, review) or ctx.has_permission(PERM_DELETE)):
        raise ForbiddenReviewError("Only the creator or reviews:delete may cancel this review")
    if is_terminal(review.status):
        raise ReviewClosedError("Review is already in a terminal state")

    body = parse_request_body(app, CancelReviewRequest) if app.current_event.body else None
    reason = body.reason if body else ""

    from domain.models import ReviewStatus
    from domain.state_machine import TransitionResult

    now = deps.clock().now_iso()
    # An unrelated edit (a tick, a comment) must not make a cancel fail; a decision that
    # landed first must.
    result, review = repo.transition_with_retry(
        review,
        new_status=ReviewStatus.CANCELLED,
        now_iso=now,
        extra_attrs={"cancel_reason": reason} if reason else None,
    )
    if result is TransitionResult.ILLEGAL_FROM:
        raise InvalidTransitionError(f"A {review.status.value} review cannot be cancelled")
    if result is TransitionResult.ALREADY_IN_TARGET:
        raise ReviewClosedError("Review is already cancelled")
    if result is TransitionResult.VERSION_MOVED:
        raise ReviewClosedError("Review was modified concurrently; retry")

    # Workflow reviews: resume the paused pipeline down its error path.
    sfn_callback.send_failure(
        review,
        error=sfn_callback.ERROR_REVIEW_CANCELLED,
        cause=reason,
        stamper=repo,
    )
    # Delete both schedules.
    deps.get_scheduler().delete_both(review_id=review_id, tenant_id=ctx.tenant_id)
    deps.EventPublisher().publish(_review_cancelled_event(review, reason))
    return no_content_response()


# ---------------------------------------------------------------------------
# POST /reviews/{id}/reassign — reviews:assign
# ---------------------------------------------------------------------------


@app.post("/reviews/<review_id>/reassign")
@tracer.capture_method
def reassign(review_id: str) -> Any:
    """Replace the review's assignees in one transaction; ``[]`` returns it to its queue."""
    ctx = get_current_context()
    _require(ctx, PERM_ASSIGN)
    body = parse_request_body(app, ReassignRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot reassign a terminal review")
    _check_version(review, body.expected_version)
    member = service.queue_member(repo, ctx, review.queue_id)
    _authorize_reassign(ctx, review, body.assignees, queue_member=member)
    _refuse_owner_assignees(ctx, review, body.assignees)

    now = deps.clock().now_iso()
    if not repo.reassign(review, body.assignees, by=ctx.user_id, now_iso=now):
        raise StaleWriteError("The review changed since it was read; reload and retry")
    deps.EventPublisher().publish(
        ReviewReassigned(
            review_id=review.review_id,
            queue_id=review.queue_id,
            from_assignees=list(review.assignees),
            to_assignees=list(body.assignees),
        )
    )
    updated = service.load_review(repo, review_id)
    if updated.assignees:
        deps.EventPublisher().publish(
            ReviewAssigned(
                review_id=updated.review_id,
                title=updated.title,
                queue_id=updated.queue_id,
                assignees=[a for a in updated.assignees if a not in review.assignees],
            )
        )
    return json_response(service.review_to_response(updated))


def _authorize_reassign(ctx, review, assignees: list[str], *, queue_member: bool) -> None:
    """Object-level authorization for reassignment.

    The caller must have a stake in the review: its creator, an admin, a current
    assignee, or a member of its queue. Assigning it to oneself is narrower: the creator
    or an admin (members claim instead, which is bounded by the lease).
    """
    is_admin = access.is_admin(ctx)
    is_creator = access.is_creator(ctx, review)
    if not (is_admin or is_creator or queue_member or ctx.user_id in review.assignees):
        raise ForbiddenReviewError("Only the creator, an assignee or a queue member may reassign")
    if (
        ctx.user_id in assignees
        and ctx.user_id not in review.assignees
        and not (is_admin or is_creator)
    ):
        raise ForbiddenReviewError("Claim the review from its queue to take it yourself")


def _refuse_owner_assignees(ctx, review, assignees: list[str]) -> None:
    """The asset owner cannot be assigned, on reassign as on create."""
    if not assignees or not review.assets:
        return
    owner = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id).effective_owner
    )
    if owner and owner in assignees:
        raise SelfReviewForbiddenError("The asset owner cannot be assigned as a reviewer")


def _check_version(review, expected: int | None) -> None:
    if expected is not None and expected != review.version:
        raise StaleWriteError("The review changed since it was read; reload and retry")


# ---------------------------------------------------------------------------
# POST /reviews/{id}/move | /claim | /release — queue work (review-queues)
# ---------------------------------------------------------------------------


@app.post("/reviews/<review_id>/move")
@tracer.capture_method
def move(review_id: str) -> Any:
    """Move a review to another queue, unassigned (its claim and assignees are cleared)."""
    ctx = get_current_context()
    _require(ctx, PERM_ASSIGN)
    body = parse_request_body(app, MoveRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot move a terminal review")
    _check_version(review, body.expected_version)
    member = service.queue_member(repo, ctx, review.queue_id)
    if not (access.is_admin(ctx) or access.is_creator(ctx, review) or member):
        raise ForbiddenReviewError("Only the creator, an admin or a queue member may move a review")
    now = deps.clock().now_iso()
    target = ensure_system_queue(repo, ctx.tenant_id, body.queue_id, now)
    if target is None:
        raise QueueNotFoundError(body.queue_id)
    if not repo.move(review, target.queue_id, by=ctx.user_id, now_iso=now):
        raise StaleWriteError("The review changed since it was read; reload and retry")
    events = deps.EventPublisher()
    events.publish(
        ReviewMoved(
            review_id=review.review_id,
            from_queue_id=review.queue_id,
            to_queue_id=target.queue_id,
            moved_by=ctx.user_id,
        )
    )
    moved = service.load_review(repo, review_id)
    publish_arrival(moved)
    return json_response(service.review_to_response(moved))


@app.post("/reviews/<review_id>/claim")
@tracer.capture_method
def claim(review_id: str) -> Any:
    """Take a review from its queue: the caller becomes its sole assignee for the lease."""
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    claimed = take(repo, ctx, review)
    if claimed is None:
        raise ClaimTakenError()
    return json_response(service.review_to_response(claimed))


@app.post("/reviews/<review_id>/release")
@tracer.capture_method
def release(review_id: str) -> Any:
    """Give a claimed review back to its queue."""
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    now = deps.clock().now_iso()
    if not release_capability(ctx, review, now_iso=now).allowed:
        raise NotAssignedError("You do not hold a claim on this review")
    if not repo.release(review, ctx.user_id, now_iso=now):
        raise StaleWriteError("The review changed since it was read; reload and retry")
    deps.EventPublisher().publish(
        ReviewReleased(
            review_id=review.review_id, queue_id=review.queue_id, released_by=ctx.user_id
        )
    )
    released = service.load_review(repo, review_id)
    publish_arrival(released)
    return json_response(service.review_to_response(released))


def take(repo, ctx, review) -> Any:
    """Claim ``review`` for the caller; the claimed review, or None when it is not takeable.

    Raises for a caller who may never take it (not a member, the requester, the asset
    owner, no ``reviews:decide``); returns None when someone else got there first.
    """
    now = deps.clock().now_iso()
    member = service.queue_member(repo, ctx, review.queue_id)
    facts = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )
    capability = claim_capability(ctx, review, owner_facts=facts, queue_member=member, now_iso=now)
    if not capability.allowed:
        if capability.reason in ("claimed_by_other", "assigned"):
            return None
        if capability.reason == "review_closed":
            raise ReviewClosedError("This review is closed")
        raise ForbiddenReviewError(f"You cannot claim this review ({capability.reason})")
    queue = repo.get_queue(ctx.tenant_id, review.queue_id)
    lease = queue.claim_lease_minutes if queue else DEFAULT_CLAIM_LEASE_MINUTES
    if not repo.claim(review, ctx.user_id, lease_minutes=lease, now_iso=now):
        return None
    claimed = service.load_review(repo, review.review_id)
    deps.EventPublisher().publish(
        ReviewClaimed(
            review_id=claimed.review_id,
            queue_id=claimed.queue_id,
            claimed_by=ctx.user_id,
            expires_at=claimed.claim_expires_at,
        )
    )
    return claimed


def publish_arrival(review) -> None:
    """Announce a review landing somewhere: to its assignees, or to its queue's members."""
    events = deps.EventPublisher()
    if review.assignees:
        events.publish(
            ReviewAssigned(
                review_id=review.review_id,
                title=review.title,
                queue_id=review.queue_id,
                assignees=list(review.assignees),
            )
        )
    else:
        members = deps.get_repository().list_queue_members(review.tenant_id, review.queue_id)
        events.publish(
            ReviewQueued(
                review_id=review.review_id,
                queue_id=review.queue_id,
                title=review.title,
                priority=review.priority.value,
                due_at=review.due_at,
                notify_user_ids=[m.member_id for m in members if m.kind.value == "user"],
            )
        )


# ---------------------------------------------------------------------------
# PUT /reviews/{id}/checklist — persisted checklist state
# ---------------------------------------------------------------------------


def _merge_checklist(repo, ctx, review, changes, now: str) -> list[dict[str, Any]]:
    """Apply per-item changes to the stored checklist.

    Each tick records who made it. Only items whose ``checked`` value changes are
    re-attributed to the caller; unchanged items keep their stored ``checked_by`` /
    ``checked_at``, and items the request does not mention are kept as they are. Item
    ids must exist on the review type, so the stored state can always satisfy (or fail)
    the decision-time completeness check.
    """
    from domain.models import ChecklistItemState

    review_type = repo.get_review_type(ctx.tenant_id, review.type_id)
    known = {item.id for item in (review_type.checklist_items if review_type else [])}
    unknown = sorted({c.item_id for c in changes} - known)
    if unknown:
        raise ReviewValidationError(f"unknown checklist items: {unknown}", field="checklist")

    current = {entry.item_id: entry for entry in review.checklist if entry.item_id in known}
    for change in changes:
        previous = current.get(change.item_id)
        if previous is not None and previous.checked == change.checked:
            continue
        current[change.item_id] = ChecklistItemState(
            item_id=change.item_id,
            checked=change.checked,
            checked_by=ctx.user_id if change.checked else None,
            checked_at=now if change.checked else None,
        )
    return [entry.model_dump(mode="json", exclude_none=True) for entry in current.values()]


@app.put("/reviews/<review_id>/checklist")
@tracer.capture_method
def update_checklist(review_id: str) -> Any:
    """Persist checklist ticks on the review record.

    "Checklist state persists with the review record" — ticks survive reloads
    and sessions instead of living in ephemeral client state. Acting assignees
    with ``reviews:decide`` only (same gate as annotating); a tick is a write
    action, so it also drives pending → in_progress.
    """
    ctx = get_current_context()
    _require(ctx, PERM_DECIDE)
    body = parse_request_body(app, UpdateChecklistRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot update the checklist of a terminal review")

    owner_facts = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )
    if not access.can_annotate(
        ctx, review, owner_facts=owner_facts, now_iso=deps.clock().now_iso()
    ):
        raise ForbiddenReviewError("Checklist updates require an assignee with reviews:decide")

    from domain.state_machine import ensure_in_progress

    effect = ensure_in_progress(ctx, review)
    if effect.should_transition:
        repo.bump_in_progress(review.review_id, review.version, deps.clock().now_iso())
        review = service.load_review(repo, review_id)

    now = deps.clock().now_iso()
    state = _merge_checklist(repo, ctx, review, body.checklist, now)
    if not repo.update_review_metadata(
        review_id, expected_version=review.version, attrs={"checklist": state}, now_iso=now
    ):
        raise ReviewClosedError("Review was modified concurrently; retry")
    service.renew_claim_if_mine(repo, ctx, review)
    return json_response(service.review_to_response(service.load_review(repo, review_id)))


# ---------------------------------------------------------------------------
# POST /reviews/{id}/skip — reviews:decide, required reason
# ---------------------------------------------------------------------------


@app.post("/reviews/<review_id>/skip")
@tracer.capture_method
def skip(review_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_DECIDE)
    body = parse_request_body(app, SkipRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot skip a terminal review")

    now = deps.clock().now_iso()
    # Skip gives up the caller's OWN assignment only (fixes the team-wide skip):
    # a claimant hands the review back, a named assignee drops off. When nobody is left
    # the review waits in its queue again and its members hear about it.
    if ctx.user_id not in review.assignees:
        raise ForbiddenReviewError("Only a current assignee may skip this review")
    if review.claim_user_id == ctx.user_id:
        applied = repo.release(review, ctx.user_id, now_iso=now, state=RowState.SKIPPED)
    else:
        remaining = [a for a in review.assignees if a != ctx.user_id]
        applied = repo.reassign(
            review, remaining, by=ctx.user_id, now_iso=now, closed_state=RowState.SKIPPED
        )
    if not applied:
        raise StaleWriteError("The review changed since it was read; reload and retry")
    logger.info(
        "Review skipped",
        extra={"review_id": review_id, "skipped_by": ctx.user_id, "reason": body.reason},
    )
    after = service.load_review(repo, review_id)
    if after.is_unassigned:
        publish_arrival(after)
    return no_content_response()


# ---------------------------------------------------------------------------
# POST /reviews/{id}/resubmit — requester/asset-owner
# ---------------------------------------------------------------------------


@app.post("/reviews/<review_id>/resubmit")
@tracer.capture_method
def resubmit(review_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_CREATE)
    body = parse_request_body(app, ResubmitRequest) if app.current_event.body else None
    notes = body.notes if body else ""
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)

    # Requester or asset owner only.
    owner_facts = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )
    is_owner = owner_facts is not None and owner_facts.effective_owner == ctx.user_id
    if not (access.is_creator(ctx, review) or is_owner or ctx.has_permission(PERM_ADMIN)):
        raise ForbiddenReviewError("Only the requester or asset owner may resubmit")

    # Only a review whose changes were requested can be resubmitted.
    from domain.models import ReviewStatus

    if review.status != ReviewStatus.CHANGES_REQUESTED:
        raise ReviewClosedError(
            f"Only a review with requested changes can be resubmitted (status: {review.status.value})"
        )
    if review.step_token:
        # A workflow review's task token was spent by the request_changes callback: the
        # pipeline already continued down its changes_requested branch and nothing is
        # waiting on a second cycle. The pipeline re-runs to open a new review with a new
        # token.
        raise ReviewClosedError(
            "This review belongs to a pipeline run that has already continued; re-run the "
            "pipeline to request a new review"
        )

    # Revision-limit guard.
    review_type = repo.get_review_type(ctx.tenant_id, review.type_id)
    max_cycles = review_type.max_revision_cycles if review_type else 10
    if review.revision_cycle + 1 > max_cycles:
        raise LimitExceededError(
            "Revision limit reached", details={"maxRevisionCycles": max_cycles}
        )

    now = deps.clock().now_iso()
    # Each cycle gets a FRESH deadline: the type SLA times the priority multiplier,
    # counted from the resubmit. The old due date is usually already past,
    # which previously left the reopened cycle with no timeout at all. The schedules are
    # replaced first and their fencing refs are written in the same guarded update.
    sla_hours = (review_type.default_sla_hours if review_type else 24.0) * (
        review.priority.sla_multiplier
    )
    due_at = deps.clock().plus_hours_iso(sla_hours)
    try:
        timeout_ref, sla_ref = deps.get_scheduler().replace_both(
            tenant_id=ctx.tenant_id,
            review_id=review_id,
            timeout_at=timeout_for(due_at, review.overdue_grace_hours),
            due_at=due_at,
        )
        extra: dict[str, Any] = {
            "due_at": due_at,
            "timeout_at": timeout_for(due_at, review.overdue_grace_hours),
            "sla_hours": sla_hours,
            "timeout_schedule_ref": timeout_ref,
            "sla_schedule_ref": sla_ref,
            "checklist": [],
        }
        updated = repo.resubmit_review(
            review, expected_version=review.version, now_iso=now, extra_attrs=extra
        )
    except repo.table.meta.client.exceptions.ConditionalCheckFailedException as exc:
        _restore_schedules(repo, review_id)
        raise ReviewClosedError("Review was modified concurrently; retry") from exc
    except Exception:
        _restore_schedules(repo, review_id)
        raise

    # Re-open closed rows for the new cycle (sole re-open path). The queue row
    # always reopens, so the new cycle is never stranded: with no assignee it waits in
    # its queue (a claimant's claim ended with the cycle).
    repo.reopen_rows(updated)
    repo.resolve_change_requests(review_id, updated.revision_cycle, now)
    deps.EventPublisher().publish(_review_resubmitted_event(updated, notes))
    current = service.load_review(repo, review_id)
    if current.is_unassigned:
        publish_arrival(current)
    return json_response(service.review_to_response(current))


def _restore_schedules(repo, review_id: str) -> None:
    """After losing a schedule-first race, put back the schedules the winner stored.

    Best effort: the caller is already returning 409, and an un-restored schedule is the
    pre-existing failure mode, not a new one.
    """
    from domain.models import ReviewStatus

    fresh = repo.get_review(review_id)
    # Only an open review has live schedules: a decision deleted them, and a
    # changes-requested review waits for its resubmit to schedule the next cycle.
    if fresh is None or fresh.status not in (ReviewStatus.PENDING, ReviewStatus.IN_PROGRESS):
        return
    try:
        deps.get_scheduler().restore(fresh)
    except Exception:  # noqa: BLE001 - never mask the 409
        logger.warning("Could not restore review schedules", extra={"review_id": review_id})


# ---------------------------------------------------------------------------
# Event builders (thin — reuse the domain event dataclasses)
# ---------------------------------------------------------------------------


def _review_updated_event(review):
    from domain.events import ReviewUpdated

    return ReviewUpdated(
        review_id=review.review_id,
        status=review.status.value,
        priority=review.priority.value,
        due_at=review.due_at,
    )


def _review_cancelled_event(review, reason: str):
    from domain.events import ReviewCancelled

    return ReviewCancelled(review_id=review.review_id, reason=reason)


def _review_resubmitted_event(review, notes: str):
    from domain.events import ReviewResubmitted

    return ReviewResubmitted(
        review_id=review.review_id,
        revision_cycle=review.revision_cycle,
        notes=notes,
        title=review.title,
        assignees=list(review.assignees),
        queue_id=review.queue_id,
    )
