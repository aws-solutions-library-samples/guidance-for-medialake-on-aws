"""Saved filters: searches over reviews that own nothing.

Anyone with ``reviews:read`` keeps private filters; shared filters need ``reviews:admin``.
Contents are always limited to queues the caller may see. My reviews reads the caller's
GSI2 partition (authoritative); every other filter reads the projection.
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
    FilterNotFoundError,
    ForbiddenReviewError,
    LimitExceededError,
    StaleWriteError,
    SystemResourceError,
)
from domain.events import ReviewFilterUpdated
from domain.models import (
    MAX_FILTERS_PER_OWNER,
    Filter,
    FilterAssignee,
    FilterCriteria,
    FilterVisibility,
    Priority,
    ReviewStatus,
)
from domain.system_queues import (
    ALL_REVIEWS_FILTER_ID,
    MY_REVIEWS_FILTER_ID,
    SYSTEM_FILTER_IDS,
    ensure_system_filters,
)
from infra import search_gateway

from models import FilterRequest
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


def _require(ctx, permission: str) -> None:
    if not ctx.has_permission(permission):
        raise ForbiddenReviewError(f"Missing permission: {permission}")


def _can_see(ctx, flt: Filter) -> bool:
    if flt.filter_id == ALL_REVIEWS_FILTER_ID:
        return access.is_admin(ctx)
    return flt.visibility == FilterVisibility.SHARED or flt.owner_id == ctx.user_id


def _can_edit(ctx, flt: Filter) -> bool:
    if flt.is_system:
        return False
    if flt.visibility == FilterVisibility.SHARED:
        return access.is_admin(ctx)
    return flt.owner_id == ctx.user_id


def _dto(flt: Filter) -> dict[str, Any]:
    return flt.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


def _load(repo, ctx, filter_id: str) -> Filter:
    if filter_id in SYSTEM_FILTER_IDS:
        ensure_system_filters(repo, ctx.tenant_id, deps.clock().now_iso())
    flt = repo.get_filter(ctx.tenant_id, filter_id)
    if flt is None or not _can_see(ctx, flt):
        raise FilterNotFoundError(filter_id)
    return flt


def _criteria(body: FilterRequest) -> FilterCriteria:
    try:
        return FilterCriteria(
            review_types=list(body.criteria.review_types),
            priorities=[Priority(p) for p in body.criteria.priorities],
            queue_ids=list(body.criteria.queue_ids),
            statuses=[ReviewStatus(s) for s in body.criteria.statuses],
            assignee=FilterAssignee(body.criteria.assignee),
        )
    except ValueError as exc:
        from domain.errors import ReviewValidationError

        raise ReviewValidationError(str(exc), field="criteria") from exc


@app.get("/reviews/filters")
@tracer.capture_method
def list_filters() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    ensure_system_filters(repo, ctx.tenant_id, deps.clock().now_iso())
    visible = [f for f in repo.list_filters(ctx.tenant_id) if _can_see(ctx, f)]
    visible.sort(key=lambda f: (not f.is_system, f.name.lower()))
    counts: dict[str, int] = {}
    try:
        counts = search_gateway.badge_counts(
            ctx,
            queue_ids=[],
            filters=visible,
            member_queue_ids=None if access.is_admin(ctx) else service.member_queue_ids(repo, ctx),
        )["filters"]
    except Exception as exc:  # advisory
        logger.warning("Filter counts unavailable", extra={"error": str(exc)})
    items = []
    for flt in visible:
        dto = _dto(flt)
        dto["count"] = counts.get(flt.filter_id)
        dto["editable"] = _can_edit(ctx, flt)
        items.append(dto)
    return json_response({"items": items})


@app.get("/reviews/filters/<filter_id>/reviews")
@tracer.capture_method
def filter_reviews(filter_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    flt = _load(repo, ctx, filter_id)
    params = app.current_event.query_string_parameters or {}
    page_size = parse_page_size(params, "pageSize", "page_size", default=20, maximum=100)
    cursor = params.get("cursor")

    if flt.filter_id == MY_REVIEWS_FILTER_ID:
        # Authoritative: the caller's open user-assignment rows (GSI2).
        reviews, next_cursor = repo.list_actor_candidates(
            ctx.user_id, page_size=page_size, cursor=cursor
        )
        items = [
            service.review_to_response(r).model_dump(by_alias=True, exclude_none=True)
            for r in reviews
        ]
        return paginated_response(
            items, next_cursor=next_cursor, page_size=page_size, convert_case=False
        )

    member_queues = None if access.is_admin(ctx) else service.member_queue_ids(repo, ctx)
    result = search_gateway.search_filter(
        flt,
        ctx,
        member_queue_ids=member_queues,
        page_size=page_size,
        cursor=cursor,
        free_text=(params.get("q") or "").strip() or None,
    )
    summary = None
    try:
        summary = search_gateway.summary(ctx, member_queue_ids=member_queues, flt=flt)
    except Exception as exc:  # advisory
        logger.warning("Filter summary unavailable", extra={"error": str(exc)})
    return paginated_response(
        service.with_review_id(result["items"]),
        next_cursor=result.get("next_cursor"),
        page_size=page_size,
        preserve_keys=frozenset({"subject_states", "timeRange"}),
        summary=summary,
    )


@app.post("/reviews/filters")
@tracer.capture_method
def create_filter() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    body = parse_request_body(app, FilterRequest)
    if body.visibility == "shared":
        _require(ctx, PERM_ADMIN)
    repo = deps.get_repository()
    mine = [f for f in repo.list_filters(ctx.tenant_id) if f.owner_id == ctx.user_id]
    if len(mine) >= MAX_FILTERS_PER_OWNER:
        raise LimitExceededError(
            f"at most {MAX_FILTERS_PER_OWNER} filters per person",
            details={"limit": MAX_FILTERS_PER_OWNER},
        )
    now = deps.clock().now_iso()
    flt = Filter(
        filter_id=new_prefixed_id("flt"),
        tenant_id=ctx.tenant_id,
        name=body.name,
        description=body.description,
        criteria=_criteria(body),
        visibility=FilterVisibility(body.visibility),
        owner_id=ctx.user_id,
        created_at=now,
        updated_at=now,
    )
    repo.create_filter(flt)
    if flt.visibility == FilterVisibility.SHARED:
        deps.EventPublisher().publish(ReviewFilterUpdated(filter_id=flt.filter_id, action="create"))
    return json_response(_dto(flt), status_code=201)


@app.put("/reviews/filters/<filter_id>")
@tracer.capture_method
def update_filter(filter_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    body = parse_request_body(app, FilterRequest)
    repo = deps.get_repository()
    flt = _load(repo, ctx, filter_id)
    if flt.is_system:
        raise SystemResourceError("A system filter cannot be changed")
    if not _can_edit(ctx, flt) or (body.visibility == "shared" and not access.is_admin(ctx)):
        raise ForbiddenReviewError("You cannot change this filter")
    expected = flt.version if body.expected_version is None else body.expected_version
    updated = flt.model_copy(
        update={
            "name": body.name,
            "description": body.description,
            "criteria": _criteria(body),
            "visibility": FilterVisibility(body.visibility),
            "updated_at": deps.clock().now_iso(),
        }
    )
    if not repo.update_filter(updated, expected_version=expected):
        raise StaleWriteError("The filter changed since it was read; reload and retry")
    if updated.visibility == FilterVisibility.SHARED or flt.visibility == FilterVisibility.SHARED:
        deps.EventPublisher().publish(ReviewFilterUpdated(filter_id=filter_id, action="update"))
    return json_response(_dto(repo.get_filter(ctx.tenant_id, filter_id)))


@app.delete("/reviews/filters/<filter_id>")
@tracer.capture_method
def delete_filter(filter_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    flt = _load(repo, ctx, filter_id)
    if flt.is_system:
        raise SystemResourceError("A system filter cannot be deleted")
    if not _can_edit(ctx, flt):
        raise ForbiddenReviewError("You cannot delete this filter")
    if not repo.delete_filter(ctx.tenant_id, filter_id, expected_version=flt.version):
        raise StaleWriteError("The filter changed since it was read; reload and retry")
    if flt.visibility == FilterVisibility.SHARED:
        deps.EventPublisher().publish(ReviewFilterUpdated(filter_id=filter_id, action="delete"))
    return no_content_response()
