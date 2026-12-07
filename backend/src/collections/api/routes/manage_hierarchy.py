"""Hierarchy, favorites, and team-ownership routes."""

from __future__ import annotations

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from dependencies import build_caller, build_service, tenant_id
from handler import app, tracer

from models import MoveCollectionRequest, TransferOwnershipRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.pagination import paginated_response

logger = Logger(child=True)


# --- hierarchy ------------------------------------------------------------


@app.get("/collections/<collection_id>/children")
@tracer.capture_method
def list_children(
    collection_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
):
    """Direct children the caller can read, paged."""
    service = build_service()
    caller = build_caller()
    children, next_cursor = service.list_children(collection_id, caller, limit=limit, cursor=cursor)
    return paginated_response(service.present_many(children, caller), next_cursor=next_cursor)


@app.get("/collections/<collection_id>/ancestors")
@tracer.capture_method
def list_ancestors(collection_id: str):
    """Root→parent chain for breadcrumb navigation.

    Not paged: the chain is bounded by the 10-level nesting limit.
    """
    service = build_service()
    caller = build_caller()
    ancestors = service.get_ancestors(collection_id, caller)
    return paginated_response(service.present_many(ancestors, caller))


@app.put("/collections/<collection_id>/parent")
@tracer.capture_method
def move_collection(collection_id: str):
    """Re-parent a collection (``parentCollectionId: null`` moves to root).

    Only this node is repointed synchronously; the subtree's denormalized
    ancestor paths are re-indexed asynchronously off ``CollectionMoved``.
    """
    body: MoveCollectionRequest = parse_request_body(app, MoveCollectionRequest)
    service = build_service()
    caller = build_caller()
    collection = service.move_collection(collection_id, body.parent_collection_id, caller)
    return json_response(service.present(collection, caller))


# --- favorites ------------------------------------------------------------


@app.post("/collections/<collection_id>/favorite")
@tracer.capture_method
def add_favorite(collection_id: str):
    """Favorite a collection for the calling user."""
    service = build_service()
    service.add_favorite(collection_id, build_caller())
    return json_response({"collection_id": collection_id, "is_favorite": True}, status_code=201)


@app.delete("/collections/<collection_id>/favorite")
@tracer.capture_method
def remove_favorite(collection_id: str):
    """Un-favorite a collection for the calling user."""
    service = build_service()
    service.remove_favorite(collection_id, build_caller(), tenant_id())
    return json_response({"collection_id": collection_id, "is_favorite": False})


# --- team ownership -------------------------------------------------------


@app.put("/collections/<collection_id>/team")
@tracer.capture_method
def transfer_ownership(collection_id: str):
    """Transfer the collection to another owning team.

    Requires the same narrow authority as delete (owner / owning-team
    Owner-Admin / tenant admin) plus membership of the target team.
    """
    body: TransferOwnershipRequest = parse_request_body(app, TransferOwnershipRequest)
    service = build_service()
    caller = build_caller()
    collection = service.transfer_ownership(collection_id, body.target_team_id, caller)
    return json_response(service.present(collection, caller))
