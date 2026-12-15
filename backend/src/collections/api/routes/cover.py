"""Cover routes (design: Cover).

* ``PUT    /collections/<id>/cover/<slot>``     set from an asset, an upload or auto — ``collections:update``
* ``DELETE /collections/<id>/cover/<slot>``     reset the slot to auto              — ``collections:update``
* ``GET    /collections/<id>/cover/credits``    upload credits, asset references    — ``collections:read``
* ``GET    /collections/<id>/cover/<slot>/image`` redirect to the upload             — ``collections:read``
* ``GET    /collections/<id>/cover/<slot>/image-url`` the short-lived URL as JSON     — ``collections:read``

``slot`` is ``poster``, ``banner`` or ``square``. The route permission is the outer gate; the
service then decides ``edit`` (or read) on the collection with the one access rule, before any
byte is decoded or stored. A pipeline sets a cover on this same route under its service
identity, which is recorded in ``setBy``.

``credits`` is a literal that must be matched before ``<slot>``: Powertools prefers static
paths, and the two have different depths for the image route.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import Response
from aws_lambda_powertools.event_handler.api_gateway import Router
from container import cover_service_for
from domain import cover as cv
from domain.cover_service import setter_of
from presenters import PRESERVE_KEYS, collection_view
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

router = Router()


class SetCoverRequest(BaseRequest):
    source: str
    asset_id: str | None = Field(default=None, max_length=128)
    representation: str | None = Field(default=None, max_length=64)
    #: The bytes of the image, base64. At most 2 MiB decoded.
    image_base64: str | None = None
    credit: str | None = None


def _collection_response(resolved):
    """The collection, with the ``cover`` of every slot (references, never storage keys)."""
    return json_response(collection_view(resolved), app=router, preserve_keys=PRESERVE_KEYS)


@router.get("/collections/<collection_id>/cover/credits")
def cover_credits(collection_id: str):
    ctx = get_current_context()
    service, caller = cover_service_for(ctx)
    return json_response({"credits": service.credits(caller, collection_id)}, app=router)


@router.get("/collections/<collection_id>/cover/<slot>/image")
def cover_image(collection_id: str, slot: str):
    """Redirect to a short-lived URL for the uploaded image, after a read check."""
    ctx = get_current_context()
    service, caller = cover_service_for(ctx)
    url = service.image_url(caller, collection_id, slot)
    return Response(
        status_code=302,
        headers={"Location": url, "Cache-Control": "private, no-store"},
        body="",
    )


@router.get("/collections/<collection_id>/cover/<slot>/image-url")
def cover_image_url(collection_id: str, slot: str):
    """The short-lived URL as JSON, after the same read check.

    A browser cannot follow the redirect of ``image`` from a credentialed fetch: the display
    bucket has no CORS rule, and none is added. The UI reads this answer through the api client
    and sets the URL as the ``src`` of an image, which needs no CORS and sends no credentials.
    """
    ctx = get_current_context()
    service, caller = cover_service_for(ctx)
    url, expires_at = service.image_url_with_expiry(caller, collection_id, slot)
    response = json_response({"url": url, "expiresAt": expires_at}, app=router)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.put("/collections/<collection_id>/cover/<slot>")
def set_cover(collection_id: str, slot: str):
    body = parse_request_body(router, SetCoverRequest)
    request = cv.parse_request(
        body.source,
        asset_id=body.asset_id,
        representation=body.representation,
        image_base64=body.image_base64,
        credit=body.credit,
    )
    ctx = get_current_context()
    service, caller = cover_service_for(ctx)
    resolved = service.set_cover(caller, collection_id, slot, request, set_by=setter_of(ctx))
    return _collection_response(resolved)


@router.delete("/collections/<collection_id>/cover/<slot>")
def reset_cover(collection_id: str, slot: str):
    ctx = get_current_context()
    service, caller = cover_service_for(ctx)
    resolved = service.reset_cover(caller, collection_id, slot, set_by=setter_of(ctx))
    return _collection_response(resolved)
