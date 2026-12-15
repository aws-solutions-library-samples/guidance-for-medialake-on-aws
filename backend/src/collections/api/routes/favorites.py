"""Favorite routes (design: Favorites).

* ``GET    /collections/favorites``         the caller's favorites     — ``collections:list``
* ``PUT    /collections/<id>/favorite``     favorite a collection      — ``collections:read``
* ``DELETE /collections/<id>/favorite``     remove the favorite        — ``collections:read``

``favorites`` is a literal path: register this router before any ``/collections/<id>`` route
and declare the literal in ``collection_authz.COLLECTION_PATH_LITERALS``. A favorite is private
to its user and has no cap. The list shows only collections the caller can still read.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.api_gateway import Router
from container import favorites_service_for
from presenters import PRESERVE_KEYS, collection_view

from shared_utilities import get_current_context, json_response
from shared_utilities.api_helpers import paginated_response
from shared_utilities.exceptions import ValidationError

router = Router()


def _limit() -> int:
    raw = (router.current_event.query_string_parameters or {}).get("limit")
    if raw is None:
        return 50
    if not raw.isdigit() or int(raw) < 1:
        raise ValidationError("limit must be a positive integer", field="limit")
    return int(raw)


@router.get("/collections/favorites")
def list_favorites():
    ctx = get_current_context()
    service, caller = favorites_service_for(ctx)
    limit = _limit()
    cursor = (router.current_event.query_string_parameters or {}).get("cursor")
    page = service.list(caller, limit=limit, cursor=cursor)
    counts = service.counts_for(page.items)
    items = [
        {**collection_view(r, counts.get(r.collection.collection_id)), "favorite": True}
        for r in page.items
    ]
    return paginated_response(
        items,
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
        page_size=limit,
        app=router,
        preserve_keys=PRESERVE_KEYS,
    )


@router.put("/collections/<collection_id>/favorite")
def add_favorite(collection_id: str):
    ctx = get_current_context()
    service, caller = favorites_service_for(ctx)
    resolved = service.add(caller, collection_id)
    return json_response({"id": resolved.collection.collection_id, "favorite": True}, app=router)


@router.delete("/collections/<collection_id>/favorite")
def remove_favorite(collection_id: str):
    ctx = get_current_context()
    service, caller = favorites_service_for(ctx)
    service.remove(caller, collection_id)
    return json_response({"id": collection_id, "favorite": False}, app=router)
