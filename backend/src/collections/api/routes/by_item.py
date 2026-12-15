"""Reverse lookup: the collections that hold an asset or an entity (design: API, Lookup).

``GET /collections/by-item?kind=asset|entity&id=<id>``  ``collections:list``

The by-ref index gives the candidates; the service keeps only collections the caller can read
and where the item is present, and returns at most 100. An asset counts when the asset itself or
one of its segments is an item.

Register this router before any ``/collections/<id>`` route, or ``by-item`` is read as an id.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.api_gateway import Router
from routes import _runtime

from shared_utilities import get_current_context, json_response

router = Router()


@router.get("/collections/by-item")
def collections_by_item():
    """List the readable collections that hold an asset or an entity (at most 100)."""
    params = router.current_event.query_string_parameters or {}
    ctx = get_current_context()
    lookup = _runtime.service_for(ctx).collections_for_item(
        _runtime.caller_from_context(ctx), params.get("kind", ""), params.get("id", "")
    )
    return json_response(
        {"collections": [c.view() for c in lookup.collections], "truncated": lookup.truncated},
        convert_case=False,
        app=router,
    )
