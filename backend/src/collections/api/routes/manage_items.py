"""Item routes of a collection (design: API, Items).

* ``GET  /collections/<id>/items``                  list by order key        ``collections.items:list``
* ``GET  /collections/<id>/items/excluded``         list the excluded ones   ``collections.items:list``
* ``POST /collections/<id>/items``                  add, at most 250         ``collections.items:add``
* ``POST /collections/<id>/items/remove``           remove, at most 250      ``collections.items:remove``
* ``PATCH /collections/<id>/items/<refKey>``        reorder or replace range ``collections.items:add``
* ``POST /collections/<id>/items/<refKey>/restore`` clear an exclusion       ``collections.items:add``

The permissions are enforced by the custom authorizer (``route_permissions``); the service
then checks the caller's access level on the collection. The ref key contains ``#``, so a
client sends it percent-encoded. A write answers with the rows it changed. Events leave only
through the relay.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from aws_lambda_powertools.event_handler.api_gateway import Router
from pydantic import model_validator
from routes import _runtime

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import paginated_response
from shared_utilities.exceptions import ValidationError
from shared_utilities.models import BaseRequest

router = Router()


class AddItemsRequest(BaseRequest):
    #: Platform references, each ``{"kind": "asset", "assetId": ...}``, ``asset_segment`` with an
    #: ``extent``, or ``entity``. Each is validated on its own so one bad entry fails alone.
    items: list[Any]


class RemoveItemsRequest(BaseRequest):
    ref_keys: list[Any]


class MoveItemRequest(BaseRequest):
    after: str | None = None
    before: str | None = None
    #: The segment's new range (a whole segment reference). Not combined with a position.
    ref: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_kind_of_change(self) -> MoveItemRequest:
        positioned = self.after is not None or self.before is not None
        if positioned and self.ref is not None:
            raise ValueError("send a position (after, before) or a new range (ref), not both")
        if not positioned and self.ref is None:
            raise ValueError("send after, before or ref")
        return self


def _query(name: str) -> str | None:
    return (router.current_event.query_string_parameters or {}).get(name)


def _limit() -> int | None:
    raw = _query("limit")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValidationError("limit must be a number", field="limit") from None


def _listing(collection_id: str, *, excluded: bool):
    ctx = get_current_context()
    listing = _runtime.service_for(ctx).list_items(
        _runtime.caller_from_context(ctx),
        collection_id,
        limit=_limit(),
        cursor=_query("cursor"),
        excluded=excluded,
    )
    return paginated_response(
        listing.view(), next_cursor=listing.next_cursor, convert_case=False, app=router
    )


def _single(result):
    """The response of a command on one item: its result and the row it changed."""
    view = result.view()
    return json_response(
        {"results": [view], "items": [view["item"]] if "item" in view else []},
        convert_case=False,
        app=router,
    )


@router.get("/collections/<collection_id>/items/excluded")
def list_excluded(collection_id: str):
    """List the items removed from the collection that a rule still matches (hidden by default)."""
    return _listing(collection_id, excluded=True)


@router.get("/collections/<collection_id>/items")
def list_items(collection_id: str):
    """List the collection's items by order key, paged with an opaque cursor."""
    return _listing(collection_id, excluded=False)


@router.post("/collections/<collection_id>/items")
def add_items(collection_id: str):
    """Add up to 250 items by hand; each entry is added, skipped or failed on its own."""
    body = parse_request_body(router, AddItemsRequest)
    ctx = get_current_context()
    outcome = _runtime.service_for(ctx).add_items(
        _runtime.caller_from_context(ctx), collection_id, body.items
    )
    return json_response(outcome.view(), convert_case=False, app=router)


@router.post("/collections/<collection_id>/items/remove")
def remove_items(collection_id: str):
    """Remove up to 250 items by hand; a rule-fed item becomes excluded and can be restored."""
    body = parse_request_body(router, RemoveItemsRequest)
    ctx = get_current_context()
    outcome = _runtime.service_for(ctx).remove_items(
        _runtime.caller_from_context(ctx), collection_id, body.ref_keys
    )
    return json_response(outcome.view(), convert_case=False, app=router)


@router.patch("/collections/<collection_id>/items/<ref_key>")
def move_item(collection_id: str, ref_key: str):
    """Reorder one item between two neighbours, or replace a segment's range."""
    body = parse_request_body(router, MoveItemRequest)
    ctx = get_current_context()
    service = _runtime.service_for(ctx)
    caller = _runtime.caller_from_context(ctx)
    key = unquote(ref_key)
    if body.ref is not None:
        outcome = service.replace_segment(caller, collection_id, key, body.ref)
        return json_response(outcome.view(), convert_case=False, app=router)
    result = service.move_item(caller, collection_id, key, after=body.after, before=body.before)
    return _single(result)


@router.post("/collections/<collection_id>/items/<ref_key>/restore")
def restore_item(collection_id: str, ref_key: str):
    """Restore an excluded item."""
    ctx = get_current_context()
    result = _runtime.service_for(ctx).restore_item(
        _runtime.caller_from_context(ctx), collection_id, unquote(ref_key)
    )
    return _single(result)
