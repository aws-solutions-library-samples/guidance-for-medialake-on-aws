"""Orphaned collections: the tenant admin's view (design: Lifecycle consumers, API → Admin).

* ``GET  /collections/orphaned``          collections the tenant owns   ``collections:admin``
* ``POST /collections/<id>/reassign``     give one to a user or a team  ``collections:admin``

A collection is orphaned when its owner was deleted (``UserDeleted``) or its team was
(``TeamDeleted``): the lifecycle consumer makes the tenant its owner. Both routes are for the
tenant admin only; the service checks the role again, so a mis-declared route permission cannot
open them.

Register this router before any ``/collections/<id>`` route, or ``orphaned`` is read as an id.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.api_gateway import Router
from container import service_for
from domain.errors import CollectionValidationError
from domain.models import Owner, OwnerKind
from presenters import PRESERVE_KEYS, collection_view
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import paginated_response
from shared_utilities.models import BaseRequest

router = Router()


class OwnerBody(BaseRequest):
    kind: str
    id: str = Field(min_length=1, max_length=128)


class ReassignRequest(BaseRequest):
    owner: OwnerBody


def _query(name: str) -> str | None:
    value = (router.current_event.query_string_parameters or {}).get(name)
    return value or None


def _limit() -> int:
    raw = _query("limit")
    if raw is None:
        return 50
    if not raw.isdigit() or int(raw) < 1:
        raise CollectionValidationError("limit must be a positive integer", field="limit")
    return int(raw)


@router.get("/collections/orphaned")
def list_orphaned():
    """List the tenant-owned collections, a page at a time (``cursor`` resumes)."""
    service, caller = service_for(get_current_context())
    limit = _limit()
    page = service.orphaned(caller, limit=limit, cursor=_query("cursor"))
    counts = service.counts_for(page.items)
    return paginated_response(
        [collection_view(r, counts.get(r.collection.collection_id)) for r in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
        page_size=limit,
        app=router,
        preserve_keys=PRESERVE_KEYS,
    )


@router.post("/collections/<collection_id>/reassign")
def reassign_collection(collection_id: str):
    """Give an orphaned collection to ``{"owner": {"kind": "user"|"team", "id": ...}}``."""
    body = parse_request_body(router, ReassignRequest)
    try:
        owner = Owner(kind=OwnerKind(body.owner.kind), id=body.owner.id)
    except ValueError:
        raise CollectionValidationError("owner.kind is not valid", field="owner.kind") from None
    service, caller = service_for(get_current_context())
    resolved = service.reassign(caller, collection_id, owner)
    counts = service.counts_for([resolved]).get(collection_id)
    return json_response(collection_view(resolved, counts), app=router, preserve_keys=PRESERVE_KEYS)
