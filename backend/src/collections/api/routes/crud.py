"""Collection CRUD and hierarchy routes.

* ``GET    /collections``                     list (filters, sort, cursor)  — ``collections:list``
* ``POST   /collections``                     create                        — ``collections:create``
* ``GET    /collections/<id>``                read                          — ``collections:read``
* ``PATCH  /collections/<id>``                update (``expectedVersion``)  — ``collections:update``
* ``DELETE /collections/<id>``                soft-delete this collection   — ``collections:delete``
* ``POST   /collections/<id>/recover``        recover a deleted root        — ``collections:delete``
* ``POST   /collections/<id>/move``           re-parent (``expectedVersion``) — ``collections:update``
* ``GET    /collections/<id>/children``       direct children               — ``collections:read``
* ``GET    /collections/<id>/ancestors``      readable ancestors, root first — ``collections:read``
* ``POST   /collections/<id>/upgrade-type``   move to a newer block major   — ``collections:update``

The permission of each route is declared in ``route_permissions.py``; the collection-level
decision (read, edit, delete, contributor on a destination) is made by the service with the
one access rule. Every read and write is keyed by the tenant of the request context.
"""

from __future__ import annotations

from typing import Any

from container import service_for
from domain.models import Owner
from handler import app, tracer
from presenters import PRESERVE_KEYS, collection_view
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import paginated_response
from shared_utilities.models import BaseRequest


class OwnerBody(BaseRequest):
    kind: str
    id: str = Field(min_length=1, max_length=128)


class CreateCollectionRequest(BaseRequest):
    name: str
    description: str = ""
    parent_id: str | None = None
    type_id: str = "default"
    metadata: dict[str, Any] = Field(default_factory=dict)
    owner: OwnerBody | None = None


class UpdateCollectionRequest(BaseRequest):
    expected_version: int = Field(ge=1)
    name: str | None = None
    description: str | None = None
    metadata: dict[str, Any] | None = None


class UpgradeTypeRequest(BaseRequest):
    major: int = Field(ge=1)
    expected_version: int | None = Field(default=None, ge=1)


class MoveCollectionRequest(BaseRequest):
    parent_id: str | None
    expected_version: int = Field(ge=1)


def _query(name: str, default: str | None = None) -> str | None:
    value = app.current_event.get_query_string_value(name, default_value=default)
    return value if value not in ("", None) else default


def _flag(name: str) -> bool:
    return (_query(name) or "").lower() in ("1", "true", "yes")


def _limit() -> int:
    raw = _query("limit")
    if raw is None:
        return 50
    from domain.errors import CollectionValidationError

    if not raw.isdigit() or int(raw) < 1:
        raise CollectionValidationError("limit must be a positive integer", field="limit")
    return int(raw)


def _one(resolved, service, status_code: int = 200):
    counts = service.counts_for([resolved]).get(resolved.collection.collection_id)
    return json_response(
        collection_view(resolved, counts),
        status_code=status_code,
        app=app,
        preserve_keys=PRESERVE_KEYS,
    )


def _page(page, service, limit: int):
    counts = service.counts_for(page.items)
    items = [collection_view(r, counts.get(r.collection.collection_id)) for r in page.items]
    return paginated_response(
        items,
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
        page_size=limit,
        app=app,
        preserve_keys=PRESERVE_KEYS,
    )


@app.get("/collections")
@tracer.capture_method(capture_response=False)
def list_collections():
    service, caller = service_for(get_current_context())
    limit = _limit()
    page = service.list(
        caller,
        parent_id=_query("parentId"),
        root_only=_flag("rootOnly"),
        owner_id=_query("ownerId"),
        type_id=_query("typeId"),
        search=_query("search"),
        favorite=_flag("favorite"),
        sort=_query("sort", "-updatedAt") or "-updatedAt",
        limit=limit,
        cursor=_query("cursor"),
    )
    return _page(page, service, limit)


@app.post("/collections")
@tracer.capture_method(capture_response=False)
def create_collection():
    body = parse_request_body(app, CreateCollectionRequest)
    service, caller = service_for(get_current_context())
    owner = None
    if body.owner is not None:
        from domain.errors import CollectionValidationError
        from domain.models import OwnerKind

        try:
            owner = Owner(kind=OwnerKind(body.owner.kind), id=body.owner.id)
        except ValueError:
            raise CollectionValidationError("owner.kind is not valid", field="owner.kind") from None
    resolved = service.create(
        caller,
        name=body.name,
        description=body.description,
        parent_id=body.parent_id,
        type_id=body.type_id,
        metadata=body.metadata,
        owner=owner,
    )
    return _one(resolved, service, 201)


@app.get("/collections/<collection_id>")
@tracer.capture_method(capture_response=False)
def get_collection(collection_id: str):
    service, caller = service_for(get_current_context())
    return _one(service.get(caller, collection_id), service)


@app.patch("/collections/<collection_id>")
@tracer.capture_method(capture_response=False)
def update_collection(collection_id: str):
    body = parse_request_body(app, UpdateCollectionRequest)
    service, caller = service_for(get_current_context())
    resolved = service.update(
        caller,
        collection_id,
        expected_version=body.expected_version,
        name=body.name,
        description=body.description,
        metadata=body.metadata,
    )
    return _one(resolved, service)


@app.delete("/collections/<collection_id>")
@tracer.capture_method(capture_response=False)
def delete_collection(collection_id: str):
    service, caller = service_for(get_current_context())
    return _one(service.delete(caller, collection_id), service)


@app.post("/collections/<collection_id>/recover")
@tracer.capture_method(capture_response=False)
def recover_collection(collection_id: str):
    service, caller = service_for(get_current_context())
    return _one(service.recover(caller, collection_id), service)


@app.post("/collections/<collection_id>/move")
@tracer.capture_method(capture_response=False)
def move_collection(collection_id: str):
    body = parse_request_body(app, MoveCollectionRequest)
    service, caller = service_for(get_current_context())
    resolved = service.move(
        caller,
        collection_id,
        parent_id=body.parent_id,
        expected_version=body.expected_version,
    )
    return _one(resolved, service)


@app.post("/collections/<collection_id>/upgrade-type")
@tracer.capture_method(capture_response=False)
def upgrade_type(collection_id: str):
    body = parse_request_body(app, UpgradeTypeRequest)
    service, caller = service_for(get_current_context())
    resolved = service.upgrade_type(
        caller, collection_id, major=body.major, expected_version=body.expected_version
    )
    return _one(resolved, service)


@app.get("/collections/<collection_id>/children")
@tracer.capture_method(capture_response=False)
def list_children(collection_id: str):
    service, caller = service_for(get_current_context())
    limit = _limit()
    page = service.children(caller, collection_id, limit=limit, cursor=_query("cursor"))
    return _page(page, service, limit)


@app.get("/collections/<collection_id>/ancestors")
@tracer.capture_method(capture_response=False)
def list_ancestors(collection_id: str):
    service, caller = service_for(get_current_context())
    ancestors = service.ancestors(caller, collection_id)
    counts = service.counts_for(ancestors)
    items = [collection_view(r, counts.get(r.collection.collection_id)) for r in ancestors]
    return json_response({"items": items}, app=app, preserve_keys=PRESERVE_KEYS)
