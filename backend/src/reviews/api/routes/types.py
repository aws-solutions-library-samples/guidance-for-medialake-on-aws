"""Review type routes: CRUD + built-in seeding.

reviews:admin except GET (reviews:read). The five system types are seeded on
first list if absent. System types are deactivate-only (never deleted).
Type ID is immutable after creation.
"""

from __future__ import annotations

from typing import Any

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]

import deps
from aws_lambda_powertools import Logger
from domain.errors import (
    ForbiddenReviewError,
    ReviewTypeNotFoundError,
    ReviewValidationError,
)
from domain.events import ReviewTypeUpdated
from domain.models import ChecklistItem, DecisionVerb, Priority, ReviewType
from domain.system_types import SYSTEM_TYPE_IDS, ensure_system_types

from models import ReviewTypeRequest
from shared_utilities import (
    get_current_context,
    json_response,
    new_prefixed_id,
    no_content_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)

PERM_READ = "reviews:read"
PERM_ADMIN = "reviews:admin"


def _require(ctx, permission: str) -> None:
    if not ctx.has_permission(permission):
        raise ForbiddenReviewError(f"Missing permission: {permission}")


def _type_to_dict(review_type: ReviewType) -> dict[str, Any]:
    return review_type.model_dump(mode="json", exclude_none=True)


def _seed_system_types(repo, tenant_id: str) -> None:
    ensure_system_types(repo, tenant_id, deps.clock().now_iso())


@app.get("/reviews/types")
@tracer.capture_method
def list_types() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_READ)
    repo = deps.get_repository()
    _seed_system_types(repo, ctx.tenant_id)
    types = repo.list_review_types(ctx.tenant_id)
    items = [_type_to_dict(t) for t in types]
    return paginated_response(items, page_size=len(items))


@app.post("/reviews/types")
@tracer.capture_method
def create_type() -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    body = parse_request_body(app, ReviewTypeRequest)
    repo = deps.get_repository()
    type_id = body.type_id or new_prefixed_id("rtype")
    if repo.get_review_type(ctx.tenant_id, type_id) is not None:
        raise ReviewValidationError(f"Review type {type_id} already exists", field="typeId")
    now = deps.clock().now_iso()
    review_type = _build_type(ctx.tenant_id, type_id, body, now, is_system=False)
    repo.put_review_type(review_type)
    deps.EventPublisher().publish(ReviewTypeUpdated(type_id=type_id, action="create"))
    return json_response(_type_to_dict(review_type), status_code=201)


@app.put("/reviews/types/<type_id>")
@tracer.capture_method
def update_type(type_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    body = parse_request_body(app, ReviewTypeRequest)
    repo = deps.get_repository()
    existing = repo.get_review_type(ctx.tenant_id, type_id)
    if existing is None and type_id in SYSTEM_TYPE_IDS:
        # Deactivating a built-in before anyone listed the types: it exists in
        # every tenant, so materialize it rather than 404.
        _seed_system_types(repo, ctx.tenant_id)
        existing = repo.get_review_type(ctx.tenant_id, type_id)
    if existing is None:
        raise ReviewTypeNotFoundError(type_id)

    now = deps.clock().now_iso()
    # System types keep their definition: an admin may only switch them on or
    # off, route them to another queue, and set their overdue grace (review-queues).
    if existing.is_system:
        existing.is_active = body.is_active
        existing.default_queue_id = body.default_queue_id or existing.default_queue_id
        existing.overdue_grace_hours = body.overdue_grace_hours
        existing.updated_at = now
        repo.put_review_type(existing)
        action = "deactivate" if not body.is_active else "update"
        deps.EventPublisher().publish(ReviewTypeUpdated(type_id=type_id, action=action))
        return json_response(_type_to_dict(existing))

    review_type = _build_type(ctx.tenant_id, type_id, body, now, is_system=False)
    review_type.created_at = existing.created_at
    repo.put_review_type(review_type)
    action = "deactivate" if not body.is_active else "update"
    deps.EventPublisher().publish(ReviewTypeUpdated(type_id=type_id, action=action))
    return json_response(_type_to_dict(review_type))


@app.delete("/reviews/types/<type_id>")
@tracer.capture_method
def delete_type(type_id: str) -> Any:
    ctx = get_current_context()
    _require(ctx, PERM_ADMIN)
    repo = deps.get_repository()
    existing = repo.get_review_type(ctx.tenant_id, type_id)
    if existing is None:
        raise ReviewTypeNotFoundError(type_id)
    if existing.is_system:
        raise ForbiddenReviewError("System types cannot be deleted, only deactivated")
    # Non-system types deactivate (soft delete) — reviews referencing the type
    # must keep resolving it. Additive archival, never a hard delete.
    existing.is_active = False
    existing.updated_at = deps.clock().now_iso()
    repo.put_review_type(existing)
    deps.EventPublisher().publish(ReviewTypeUpdated(type_id=type_id, action="deactivate"))
    return no_content_response()


def _build_type(
    tenant_id: str, type_id: str, body: ReviewTypeRequest, now: str, *, is_system: bool
) -> ReviewType:
    return ReviewType(
        type_id=type_id,
        tenant_id=tenant_id,
        name=body.name,
        description=body.description,
        default_sla_hours=body.default_sla_hours,
        default_priority=Priority(body.default_priority),
        allowed_decisions=[DecisionVerb(d) for d in body.allowed_decisions],
        requires_checklist=body.requires_checklist,
        checklist_items=[
            ChecklistItem.model_validate(c.model_dump()) for c in body.checklist_items
        ],
        max_revision_cycles=body.max_revision_cycles,
        default_queue_id=body.default_queue_id,
        overdue_grace_hours=body.overdue_grace_hours,
        is_system=is_system,
        is_active=body.is_active,
        created_at=now,
        updated_at=now,
    )
