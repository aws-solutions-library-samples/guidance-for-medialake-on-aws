"""Item membership routes — ``/collections/{id}/items``.

This is **item** membership (``collections.items:*``): whole assets and asset
segments, each a platform reference. People access lives under ``/members``
(``collections.members:*``).

An item is addressed by its canonical reference key (``ASSET#<id>``,
``ASEG#<id>#T#…``); the key is URL-encoded in paths because it carries ``#``.
"""

from __future__ import annotations

from urllib.parse import unquote

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from dependencies import build_caller, build_service
from handler import app, tracer

from models import AddItemRequest, BulkItemKeysRequest, BulkItemsRequest, ReorderItemRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.api_helpers import paginated_response

#: An item's ref is a canonical platform ref: its OTIO ``timeRange`` children
#: (``start_time``) must not be camel-cased at the API edge.
_PRESERVE = frozenset({"timeRange"})

logger = Logger(child=True)


@app.get("/collections/<collection_id>/items")
@tracer.capture_method
def list_collection_items(
    collection_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
    ordered: bool = Query(default=False),
):
    """Page a collection's items.

    ``ordered=true`` returns the WHOLE collection in play order ``(position, ref_key)``
    with no cursor — what a player or exporter needs; the default pages in key order.
    """
    service = build_service()
    if ordered:
        items = service.list_items_ordered(collection_id, build_caller())
        return paginated_response(
            [i.to_api_response() for i in items], next_cursor=None, preserve_keys=_PRESERVE
        )
    items, next_cursor = service.list_items(
        collection_id, build_caller(), limit=limit, cursor=cursor
    )
    return paginated_response(
        [i.to_api_response() for i in items], next_cursor=next_cursor, preserve_keys=_PRESERVE
    )


@app.post("/collections/<collection_id>/items")
@tracer.capture_method
def add_collection_item(collection_id: str):
    """Add a single item ``{ref, provenance?}``. Idempotent — re-adding is not an error."""
    body: AddItemRequest = parse_request_body(app, AddItemRequest)
    service = build_service()
    result = service.add_items(collection_id, [body.item_dict()], build_caller())
    status = 201 if result["added"]["count"] else 200
    return json_response(result, status_code=status, preserve_keys=_PRESERVE)


@app.post("/collections/<collection_id>/items/bulk")
@tracer.capture_method
def bulk_add_collection_items(collection_id: str):
    """Add up to 100 items in one call; reports per-item outcomes."""
    body: BulkItemsRequest = parse_request_body(app, BulkItemsRequest)
    service = build_service()
    result = service.add_items(collection_id, [i.item_dict() for i in body.items], build_caller())
    return json_response(result, preserve_keys=_PRESERVE)


@app.delete("/collections/<collection_id>/items/bulk")
@tracer.capture_method
def bulk_remove_collection_items(collection_id: str):
    """Remove up to 100 items by key in one call.

    Removing a **rule-added** item writes an exclusion tombstone so the rule
    evaluator never re-adds it.
    """
    body: BulkItemKeysRequest = parse_request_body(app, BulkItemKeysRequest)
    service = build_service()
    result = service.remove_items(collection_id, body.ref_keys, build_caller())
    return json_response(result, preserve_keys=_PRESERVE)


@app.delete("/collections/<collection_id>/items/<ref_key>")
@tracer.capture_method
def remove_collection_item(collection_id: str, ref_key: str):
    """Remove a single item (writes an exclusion when it was rule-added)."""
    service = build_service()
    result = service.remove_items(collection_id, [unquote(ref_key)], build_caller())
    return json_response(result, preserve_keys=_PRESERVE)


@app.put("/collections/<collection_id>/items/<ref_key>")
@tracer.capture_method
def replace_collection_item(collection_id: str, ref_key: str):
    """Change an item's extent: the new item takes the old one's position."""
    body: AddItemRequest = parse_request_body(app, AddItemRequest)
    service = build_service()
    item = service.replace_item(collection_id, unquote(ref_key), body.item_dict(), build_caller())
    return json_response(item.to_api_response(), preserve_keys=_PRESERVE)


@app.post("/collections/<collection_id>/items/<ref_key>/position")
@tracer.capture_method
def reorder_collection_item(collection_id: str, ref_key: str):
    """Move an item between two neighbours (``after`` / ``before`` item keys)."""
    body: ReorderItemRequest = parse_request_body(app, ReorderItemRequest)
    service = build_service()
    items = service.reorder_item(
        collection_id, unquote(ref_key), build_caller(), after=body.after, before=body.before
    )
    return json_response({"items": [i.to_api_response() for i in items]}, preserve_keys=_PRESERVE)


@app.post("/collections/<collection_id>/items/<ref_key>/reinclude")
@tracer.capture_method
def reinclude_collection_item(collection_id: str, ref_key: str):
    """Clear an exclusion tombstone so rules may re-add this item."""
    service = build_service()
    key = unquote(ref_key)
    service.reinclude_item(collection_id, key, build_caller())
    return json_response(
        {"collection_id": collection_id, "ref_key": key, "excluded": False}, preserve_keys=_PRESERVE
    )
