"""Queue routes: queues, members, contents and Next.

A queue is where a review's work lives. Its members (users and teams) and admins see it;
members claim reviews from it with Next or Claim. Contents are read from the queue's GSI2
partition (authoritative, open reviews only). Queue writes are ``reviews:admin`` and
conditional on the queue's ``version``.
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
from domain.errors import (
    ForbiddenReviewError,
    LimitExceededError,
    QueueNotEmptyError,
    QueueNotFoundError,
    ReviewValidationError,
    StaleWriteError,
    SystemResourceError,
)
from domain.events import ReviewQueueUpdated
from domain.models import (
    MAX_QUEUE_TEAM_MEMBERS,
    MAX_QUEUE_USER_MEMBERS,
    MAX_QUEUES_PER_TENANT,
    Queue,
    QueueMember,
    QueueMemberKind,
)
from domain.system_queues import SYSTEM_QUEUE_IDS, ensure_system_queues
from infra import search_gateway
from routes.directory import build_directory
from routes.reviews import take

from models import QueueMembersRequest, QueueRequest
from shared_utilities import (
    get_current_context,
    json_response,
    new_prefixed_id,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)

PERM_READ = "reviews:read"
PERM_ADMIN = "reviews:admin"
PERM_DECIDE = "reviews:decide"

#: Reviews examined per Next call before giving up (bounded like the actor loop).
_NEXT_PAGE = 25


def _require(ctx, permission: str) -> None:
    if not ctx.has_permission(permission):
        raise ForbiddenReviewError(f"Missing permission: {permission}")


def _queue_dto(queue: Queue, members: list[QueueMember] | None = None) -> dict[str, Any]:
    data = queue.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})
    if members is not None:
        data["members"] = [{"kind": m.kind.value, "id": m.member_id} for m in members]
    return data


def _load_visible_queue(repo, ctx, queue_id: str) -> tuple[Queue, list[QueueMember]]:
    """The queue and its members, or 404 when it does not exist or the caller cannot see it.

    A queue the caller may not see is reported as absent, so its existence is not
    disclosed.
    """
    if queue_id in SYSTEM_QUEUE_IDS:
        ensure_system_queues(repo, ctx.tenant_id, deps.clock().now_iso())
    queue = repo.get_queue(ctx.tenant_id, queue_id)
    if queue is None:
        raise QueueNotFoundError(queue_id)
    members = repo.list_queue_members(ctx.tenant_id, queue_id)
    if not access.can_see_queue(ctx, queue, members):
        raise QueueNotFoundError(queue_id)
    return queue, members


# ---------------------------------------------------------------------------
# GET /reviews/queues — the queues the caller can see, with counts
# ---------------------------------------------------------------------------


@app.get("/reviews/queues")
@tracer.capture_method
def list_queues() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    ensure_system_queues(repo, ctx.tenant_id, deps.clock().now_iso())
    if getattr(ctx, "is_service", False):
        # A service principal holding reviews:read (the nodes service's Queue picker) gets
        # every queue's id and name and nothing else: a pipeline author routes work to a
        # queue they need not be a member of, and names are all a picker needs. Members,
        # counts and settings stay with members and admins.
        queues = sorted(
            repo.list_queues(ctx.tenant_id), key=lambda q: (not q.is_system, q.name.lower())
        )
        return json_response(
            {
                "items": [
                    {"queueId": q.queue_id, "name": q.name, "isSystem": q.is_system} for q in queues
                ]
            }
        )
    by_queue: dict[str, list[QueueMember]] = {}
    for member in repo.list_all_queue_members(ctx.tenant_id):
        by_queue.setdefault(member.queue_id, []).append(member)
    visible = [
        q
        for q in repo.list_queues(ctx.tenant_id)
        if access.can_see_queue(ctx, q, by_queue.get(q.queue_id, []))
    ]
    visible.sort(key=lambda q: (not q.is_system, q.name.lower()))
    counts: dict[str, Any] = {}
    try:
        counts = search_gateway.badge_counts(
            ctx,
            queue_ids=[q.queue_id for q in visible],
            filters=[],
            member_queue_ids=None if access.is_admin(ctx) else [q.queue_id for q in visible],
        )["queues"]
    except Exception as exc:  # SearchUnavailableError — counts are advisory
        logger.warning("Queue counts unavailable", extra={"error": str(exc)})
    items = []
    for queue in visible:
        dto = _queue_dto(queue, by_queue.get(queue.queue_id, []))
        dto["counts"] = counts.get(queue.queue_id)
        dto["isMember"] = access.is_queue_member(ctx, by_queue.get(queue.queue_id, []))
        items.append(dto)
    return json_response({"items": items})


@app.get("/reviews/queues/<queue_id>")
@tracer.capture_method
def get_queue(queue_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    queue, members = _load_visible_queue(repo, ctx, queue_id)
    dto = _queue_dto(queue, members)
    dto["isMember"] = access.is_queue_member(ctx, members)
    return json_response(dto)


# ---------------------------------------------------------------------------
# GET /reviews/queues/{id}/reviews — contents (authoritative, open reviews)
# ---------------------------------------------------------------------------


@app.get("/reviews/queues/<queue_id>/reviews")
@tracer.capture_method
def queue_reviews(queue_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    _load_visible_queue(repo, ctx, queue_id)
    params = app.current_event.query_string_parameters or {}
    page_size = parse_page_size(params, "pageSize", "page_size", default=20, maximum=100)
    assigned = (params.get("assigned") or "").lower()
    accept = None
    if assigned == "false":
        accept = lambda r: r.is_unassigned  # noqa: E731
    elif assigned == "true":
        accept = lambda r: not r.is_unassigned  # noqa: E731
    reviews, next_cursor = repo.list_queue_reviews(
        queue_id, page_size=page_size, cursor=params.get("cursor"), accept=accept
    )
    items = [
        service.review_to_response(r).model_dump(by_alias=True, exclude_none=True) for r in reviews
    ]
    summary = None
    try:
        summary = search_gateway.summary(ctx, queue_id=queue_id)
    except Exception as exc:  # advisory
        logger.warning("Queue summary unavailable", extra={"error": str(exc)})
    return paginated_response(
        items, next_cursor=next_cursor, page_size=page_size, convert_case=False, summary=summary
    )


# ---------------------------------------------------------------------------
# POST /reviews/queues/{id}/next — claim the next review the caller can take
# ---------------------------------------------------------------------------


@app.post("/reviews/queues/<queue_id>/next")
@tracer.capture_method
def next_review(queue_id: str) -> Any:
    """Claim the first review in queue order the caller may take.

    Skips reviews held by a live claim or named assignees, ones the caller created, owns
    the asset of, or deferred. Returns ``{}`` (not 404) when there is nothing to take.
    """
    ctx = get_current_context()
    _require(ctx, PERM_DECIDE)
    repo = deps.get_repository()
    queue, members = _load_visible_queue(repo, ctx, queue_id)
    if not (access.is_queue_member(ctx, members) or access.is_admin(ctx)):
        raise ForbiddenReviewError("Only members of this queue can take its reviews")
    now = deps.clock().now_iso()

    def takeable(review) -> bool:
        if (
            review.identity_deferred_by == ctx.user_id
            and (review.identity_deferred_until or "") > now
        ):
            return False
        # Next is for new work: a review the caller already holds is not offered again
        # (POST /reviews/{id}/claim renews it), or Next would return it forever.
        if review.claim_user_id == ctx.user_id and review.claim_is_live(now):
            return False
        return access.can_take(ctx, review, queue_member=True, now_iso=now)

    cursor = None
    for _ in range(4):
        candidates, cursor = repo.list_queue_reviews(
            queue.queue_id, page_size=_NEXT_PAGE, cursor=cursor, accept=takeable
        )
        for candidate in candidates:
            claimed = take(repo, ctx, candidate)
            if claimed is not None:
                return json_response(service.review_to_response(claimed))
        if not cursor:
            break
    return json_response({})


# ---------------------------------------------------------------------------
# Queue CRUD (reviews:admin)
# ---------------------------------------------------------------------------


@app.post("/reviews/queues")
@tracer.capture_method
def create_queue() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    body = parse_request_body(app, QueueRequest)
    repo = deps.get_repository()
    if len(repo.list_queues(ctx.tenant_id)) >= MAX_QUEUES_PER_TENANT:
        raise LimitExceededError(
            f"at most {MAX_QUEUES_PER_TENANT} queues per tenant",
            details={"limit": MAX_QUEUES_PER_TENANT},
        )
    queue_id = body.queue_id or new_prefixed_id("q")
    if queue_id in SYSTEM_QUEUE_IDS:
        raise SystemResourceError(f"{queue_id} is a system queue id")
    now = deps.clock().now_iso()
    queue = Queue(
        queue_id=queue_id,
        tenant_id=ctx.tenant_id,
        name=body.name,
        description=body.description,
        claim_lease_minutes=body.claim_lease_minutes,
        overdue_grace_hours=body.overdue_grace_hours,
        created_at=now,
        updated_at=now,
    )
    if not repo.create_queue(queue):
        raise ReviewValidationError(f"queue {queue_id} already exists", field="queueId")
    deps.EventPublisher().publish(ReviewQueueUpdated(queue_id=queue_id, action="create"))
    return json_response(_queue_dto(queue, []), status_code=201)


@app.put("/reviews/queues/<queue_id>")
@tracer.capture_method
def update_queue(queue_id: str) -> Any:
    """Replace a queue's settings; system queues keep their id, name and system flag."""
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    body = parse_request_body(app, QueueRequest)
    if body.expected_version is None:
        raise ReviewValidationError("expectedVersion is required", field="expectedVersion")
    repo = deps.get_repository()
    queue, members = _load_visible_queue(repo, ctx, queue_id)
    if queue.is_system and body.name != queue.name:
        raise SystemResourceError("A system queue cannot be renamed")
    updated = queue.model_copy(
        update={
            "name": body.name,
            "description": body.description,
            "claim_lease_minutes": body.claim_lease_minutes,
            "overdue_grace_hours": body.overdue_grace_hours,
            "updated_at": deps.clock().now_iso(),
        }
    )
    if not repo.update_queue(updated, expected_version=body.expected_version):
        raise StaleWriteError("The queue changed since it was read; reload and retry")
    deps.EventPublisher().publish(ReviewQueueUpdated(queue_id=queue_id, action="update"))
    return json_response(_queue_dto(repo.get_queue(ctx.tenant_id, queue_id), members))


@app.delete("/reviews/queues/<queue_id>")
@tracer.capture_method
def delete_queue(queue_id: str) -> Any:
    """Delete an empty, non-system queue (and its member rows)."""
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    repo = deps.get_repository()
    queue, _ = _load_visible_queue(repo, ctx, queue_id)
    if queue.is_system:
        raise SystemResourceError("A system queue cannot be deleted")
    if repo.queue_has_open_reviews(queue_id):
        raise QueueNotEmptyError(queue_id)
    params = app.current_event.query_string_parameters or {}
    expected = params.get("expectedVersion")
    version = int(expected) if expected and expected.isdigit() else queue.version
    if not repo.delete_queue(ctx.tenant_id, queue_id, expected_version=version):
        raise StaleWriteError("The queue changed since it was read; reload and retry")
    deps.EventPublisher().publish(ReviewQueueUpdated(queue_id=queue_id, action="delete"))
    return no_content_response()


# ---------------------------------------------------------------------------
# Members (reviews:admin)
# ---------------------------------------------------------------------------


@app.get("/reviews/queues/<queue_id>/members")
@tracer.capture_method
def list_members(queue_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    _, members = _load_visible_queue(repo, ctx, queue_id)
    return json_response({"items": [{"kind": m.kind.value, "id": m.member_id} for m in members]})


@app.put("/reviews/queues/<queue_id>/members")
@tracer.capture_method
def replace_members(queue_id: str) -> Any:
    """Set the queue's members to exactly the given users and teams (version-guarded)."""
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    body = parse_request_body(app, QueueMembersRequest)
    repo = deps.get_repository()
    queue, _ = _load_visible_queue(repo, ctx, queue_id)
    wanted = list({(m.kind, m.id): m for m in body.members}.values())
    users = [m.id for m in wanted if m.kind == "user"]
    teams = [m.id for m in wanted if m.kind == "team"]
    if len(users) > MAX_QUEUE_USER_MEMBERS or len(teams) > MAX_QUEUE_TEAM_MEMBERS:
        raise LimitExceededError(
            f"at most {MAX_QUEUE_USER_MEMBERS} users and {MAX_QUEUE_TEAM_MEMBERS} teams per queue",
            details={"users": MAX_QUEUE_USER_MEMBERS, "teams": MAX_QUEUE_TEAM_MEMBERS},
        )
    directory = build_directory(ctx.tenant_id)
    known_users = {u["id"] for u in directory["users"]}
    known_teams = {t["id"] for t in directory["teams"]}
    unknown = [u for u in users if u not in known_users] + [
        t for t in teams if t not in known_teams
    ]
    if unknown:
        raise ReviewValidationError(
            f"unknown users or teams: {', '.join(sorted(unknown))}", field="members"
        )
    now = deps.clock().now_iso()
    members = [
        QueueMember(
            queue_id=queue_id,
            tenant_id=ctx.tenant_id,
            member_id=m.id,
            kind=QueueMemberKind(m.kind),
            added_by=ctx.user_id,
            added_at=now,
        )
        for m in wanted
    ]
    if not repo.replace_queue_members(
        queue, members, expected_version=body.expected_version, now_iso=now
    ):
        raise StaleWriteError("The queue changed since it was read; reload and retry")
    deps.EventPublisher().publish(ReviewQueueUpdated(queue_id=queue_id, action="members_changed"))
    return json_response(
        _queue_dto(
            repo.get_queue(ctx.tenant_id, queue_id),
            repo.list_queue_members(ctx.tenant_id, queue_id),
        )
    )
