"""Collection CRUD routes — create, read, list, update, delete, recover."""

from __future__ import annotations

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from dependencies import build_caller, build_service, tenant_id
from handler import app, tracer

from models import CreateCollectionRequest, UpdateCollectionRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.pagination import paginated_response

logger = Logger(child=True)


def _bool_param(name: str) -> bool | None:
    """Read a tri-state boolean query parameter (absent / true / false)."""
    raw = app.current_event.get_query_string_value(name, None)
    if raw is None or raw == "":
        return None
    return str(raw).strip().lower() in {"true", "1", "yes"}


def _str_param(name: str) -> str | None:
    raw = app.current_event.get_query_string_value(name, None)
    return raw or None


@app.post("/collections")
@tracer.capture_method
def create_collection():
    """Create a collection (user-owned by default, or team-owned)."""
    body: CreateCollectionRequest = parse_request_body(app, CreateCollectionRequest)
    service = build_service()
    caller = build_caller()
    collection = service.create_collection(
        name=body.name,
        caller=caller,
        tenant_id=tenant_id(),
        description=body.description,
        collection_type_id=body.collection_type_id,
        parent_collection_id=body.parent_collection_id,
        membership_type=body.membership_type,
        owner_team_id=body.owner_team_id,
        color=body.color,
        metadata=body.metadata,
        tags=body.tags,
        creation_context=body.creation_context,
    )
    return json_response(service.present(collection, caller), status_code=201)


@app.get("/collections")
@tracer.capture_method
def list_collections(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
):
    """List the collections the caller can read.

    Supported filters: ``isShared``, ``search``, ``ownerId``, ``teamId``,
    ``collectionTypeId``, ``parentCollectionId``, ``rootOnly``,
    ``creationSource``, ``pipelineId``; plus ``sortBy`` / ``sortOrder``.
    Filters are applied server-side — silently returning everything for a
    narrowing filter is worse than an error.
    """
    service = build_service()
    caller = build_caller()
    collections, next_cursor = service.list_collections(
        caller,
        limit=limit,
        cursor=cursor,
        is_shared=_bool_param("isShared"),
        search=_str_param("search"),
        owner_id=_str_param("ownerId"),
        team_id=_str_param("teamId"),
        collection_type_id=_str_param("collectionTypeId"),
        parent_collection_id=_str_param("parentCollectionId"),
        root_only=bool(_bool_param("rootOnly")),
        creation_source=_str_param("creationSource"),
        pipeline_id=_str_param("pipelineId"),
        sort_by=_str_param("sortBy") or "updated_at",
        sort_order=_str_param("sortOrder") or "desc",
    )
    return paginated_response(service.present_many(collections, caller), next_cursor=next_cursor)


@app.get("/collections/favorites")
@tracer.capture_method
def list_favorites(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
):
    """The caller's favorite collections.

    Declared before ``/collections/<collection_id>`` so the literal path wins.
    """
    service = build_service()
    caller = build_caller()
    favorites, next_cursor = service.list_favorites(caller, limit=limit, cursor=cursor)
    return paginated_response(service.present_many(favorites, caller), next_cursor=next_cursor)


@app.get("/collections/<collection_id>")
@tracer.capture_method
def get_collection(collection_id: str):
    """Fetch a single collection."""
    service = build_service()
    caller = build_caller()
    collection = service.get_collection(collection_id, caller)
    return json_response(service.present(collection, caller))


@app.put("/collections/<collection_id>")
@tracer.capture_method
def update_collection(collection_id: str):
    """Update mutable collection fields."""
    body: UpdateCollectionRequest = parse_request_body(app, UpdateCollectionRequest)
    updates = body.model_dump(exclude_unset=True, exclude_none=True)
    service = build_service()
    caller = build_caller()
    collection = service.update_collection(collection_id, updates, caller)
    return json_response(service.present(collection, caller))


@app.delete("/collections/<collection_id>")
@tracer.capture_method
def delete_collection(collection_id: str):
    """Soft-delete a collection (recoverable for 30 days).

    ``?cascade=true`` also deletes the subtree. Assets are never deleted.
    """
    cascade = bool(_bool_param("cascade"))
    service = build_service()
    caller = build_caller()
    collection = service.delete_collection(collection_id, caller, cascade=cascade)
    return json_response(service.present(collection, caller))


@app.post("/collections/<collection_id>/recover")
@tracer.capture_method
def recover_collection(collection_id: str):
    """Restore a soft-deleted collection within its retention window."""
    service = build_service()
    caller = build_caller()
    collection = service.recover_collection(collection_id, caller)
    return json_response(service.present(collection, caller))
