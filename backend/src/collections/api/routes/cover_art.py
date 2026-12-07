"""Collection cover art — presentation art, not an asset.

``PUT``/``DELETE`` a collection's cover, plus ``GET /collections/art-credits``,
the tenant-wide credits read for those covers.

The collection card's image. Stored in the managed Display bucket and served
through the CloudFront media plane at ``/media/display/*``, but **never a catalog
asset**: no Asset/Representation/Location row exists for it, so the asset indexer
never sees it, it cannot surface in asset search, and it does not count toward the
collection's ``asset_count``.

What this replaces
------------------
The old model stored ``coverImageAssetId`` and let the client resolve it: the card
fetched the asset, read its presigned thumbnail URL, and used that. Two hops, a
presigned URL that expires, and a cover that silently vanished if the asset was
removed from the collection. It also carried a ``coverImageCrop`` nothing ever
rendered. Both fields are gone; the crop now rides along as provenance on the art
record, because the stored bytes are already cropped.

Choosing an existing asset as the cover still works — the browser crops that
asset's image and uploads the result, so "upload a file" and "pick from the
collection" converge on one path and end in one kind of stored object.

Shape of the difference from the entities equivalent
----------------------------------------------------
Entities keep art in a sibling ``ART#`` row and write the path through the
governed metadata path, because an entity's art field is schema-declared. A
collection has no schema namespace, and the collection LIST reads core rows to
render cards — so the record is embedded on the core row instead, where one read
serves the whole page. Same bytes, same bucket, same supersede rules.

"""

from __future__ import annotations

import base64
import binascii
import json
import os
from math import gcd
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.openapi.params import Query
from dependencies import build_caller, build_service, tenant_id
from handler import app, tracer
from pydantic import ConfigDict, Field

from shared_utilities import json_response, parse_request_body
from shared_utilities.display_art import (
    MAX_BYTES,
    SLOT_ASPECTS,
    clear_superseded,
    mark_superseded,
    store_art,
    validate_slot,
)
from shared_utilities.exceptions import ValidationError
from shared_utilities.models import BaseRequest
from shared_utilities.pagination import paginated_response

logger = Logger(child=True)

#: ``ownerType`` segment of the object key.
OWNER_TYPE = "collection"

#: Fields an attributed work cannot be displayed without.
_REQUIRED_ATTRIBUTION_FIELDS = ("creatorName", "licenseCode", "licenseUrl", "sourcePageUrl")

#: base64 inflates by 4/3; a little slack for whitespace and padding so an
#: oversize image is reported as an image-size problem, not an encoding one.
_MAX_ENCODED_CHARS = int(MAX_BYTES * 4 / 3) + 1024


class CoverArtAttribution(BaseRequest):
    """Credit for an externally sourced image (absent for a user's own upload)."""

    model_config = ConfigDict(extra="forbid")

    creatorName: str | None = Field(default=None, max_length=300)  # noqa: N815 — wire name
    creatorUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    creditLine: str | None = Field(default=None, max_length=500)  # noqa: N815 — wire name
    licenseCode: str | None = Field(default=None, max_length=64)  # noqa: N815 — wire name
    licenseUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    sourcePageUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    attributionRequired: bool = False  # noqa: N815 — wire name
    modifications: list[str] = Field(default_factory=list, max_length=8)


class CoverArtWriteRequest(BaseRequest):
    """The body of a cover-art write."""

    model_config = ConfigDict(extra="forbid")

    #: The final, already-cropped image, base64-encoded. Not a URL: a server-side
    #: fetch of a caller-supplied URL is an SSRF surface, and the browser already
    #: holds the bytes it just cropped.
    imageBase64: str = Field(min_length=1, max_length=_MAX_ENCODED_CHARS)  # noqa: N815

    #: The master-pixel rect the crop came from. Provenance only — it records the
    #: framing a later re-crop should open with. Nothing renders it.
    crop: dict[str, Any] | None = None

    #: Set when the cover was baked from an asset in the library.
    sourceAssetId: str | None = Field(default=None, max_length=256)  # noqa: N815 — wire name

    attribution: CoverArtAttribution | None = None


def _aspect_ratio(width: int, height: int) -> str | None:
    """The stored image's own aspect as a reduced ``w:h`` string."""
    if width <= 0 or height <= 0:
        return None
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def _error(status: int, code: str, message: str, **extra: Any) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": code, "message": message, **extra}}, default=str),
    )


def _display_bucket() -> str:
    """The Display bucket name, read per call rather than bound at import.

    A module-level lookup would make importing this route fail on a deployment
    without the variable, taking every other collections route down with it.
    """
    bucket = os.environ.get("DISPLAY_BUCKET", "").strip()
    if not bucket:
        raise ValidationError(
            "presentation art is not configured on this deployment (DISPLAY_BUCKET unset)"
        )
    return bucket


def _decode_image(encoded: str) -> bytes:
    """Decode the base64 body, refusing anything that is not valid base64.

    ``validate=True`` matters: without it Python discards out-of-alphabet
    characters, so a truncated upload would decode to *something* and fail later
    as an unrecognised format — a far more confusing error than the transport
    problem it actually is.
    """
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(
            f"imageBase64 is not valid base64: {exc}", field="imageBase64"
        ) from exc


def _validate_attribution(attribution: CoverArtAttribution | None) -> dict[str, Any] | None:
    """Return the attribution to store, or raise if it cannot be displayed.

    If a licence requires credit, we must hold the credit BEFORE the image can be
    shown — so an unattributable image is refused here rather than rendering a
    blank credit line on a card later.
    """
    if attribution is None:
        return None
    stored = attribution.model_dump(exclude_none=True)
    if not attribution.attributionRequired:
        return stored or None
    missing = [
        name for name in _REQUIRED_ATTRIBUTION_FIELDS if not getattr(attribution, name, None)
    ]
    if missing:
        raise ValidationError(
            "attributionRequired is set, so this image cannot be displayed without "
            f"credit: missing {', '.join(missing)}",
            field="attribution",
        )
    return stored


@app.get("/collections/art-credits")
@tracer.capture_method
def list_cover_art_credits(
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = Query(default=None),
    attributedOnly: bool = Query(default=True),  # noqa: N803 — wire name
):
    """Every collection cover the caller may see, with its credit.

    The collections half of the tenant-wide credits surface. It exists separately
    from ``GET /entities/art-credits`` because there is no cross-domain read: each
    domain owns its own table, and a single endpoint would have to reach into
    another domain's partition over SigV4 to answer. The client asks both and
    merges — which also means one domain being unavailable degrades that section
    rather than blanking the whole page.

    Declared HERE, in the module ``handler.py`` imports first, so the literal path
    is registered ahead of the dynamic ``/collections/<collection_id>`` matcher in
    ``manage_collections``. Registered the other way round, Powertools would match
    that first and look up a collection whose id is ``art-credits``.

    ``attributedOnly=false`` is the provenance audit view — art whose licence
    requires no credit included. The underlying read is a bounded scan, so a large
    tenant may need more than one call; ``cursor`` resumes it.
    """
    service = build_service()
    caller = build_caller()

    credits, next_cursor = service.list_cover_art_credits(
        caller, limit=limit, cursor=cursor, attributed_only=attributedOnly
    )
    return paginated_response(credits, next_cursor=next_cursor)


@app.put("/collections/<collection_id>/cover-art/<slot>")
@tracer.capture_method
def write_cover_art(collection_id: str, slot: str):
    validate_slot(slot)
    body: CoverArtWriteRequest = parse_request_body(app, CoverArtWriteRequest)

    data = _decode_image(body.imageBase64)
    attribution = _validate_attribution(body.attribution)

    service = build_service()
    caller = build_caller()
    bucket = _display_bucket()

    stored = store_art(
        bucket=bucket,
        tenant_id=tenant_id(),
        owner_type=OWNER_TYPE,
        owner_id=collection_id,
        slot=slot,
        data=data,
    )

    # The new object may be one a previous write superseded and the caller has now
    # chosen again — reachable because keys are content-addressed. Clear the tag or
    # the lifecycle rule would reclaim the cover we are about to point at.
    clear_superseded(bucket=bucket, key=stored.key)

    width, height = SLOT_ASPECTS[slot]
    record: dict[str, Any] = {
        "mediaPath": stored.media_path,
        "objectKey": stored.key,
        "contentType": stored.content_type,
        "contentHash": stored.content_hash,
        "sizeBytes": stored.size_bytes,
        "width": stored.width,
        "height": stored.height,
        # Two aspects, deliberately. `aspect` is the shape the UI RESERVES for the
        # slot; `imageAspect` is what the stored pixels actually are. They agree for
        # anything the browser baked (it crops to the slot) and can disagree for an
        # API-written cover, because this service does not crop. Recording only the
        # slot's ratio produced a self-contradictory record — a 16:9 claim beside
        # 3:4 pixels — that a consumer trusting it would mis-lay-out.
        "aspect": f"{width}:{height}",
        "imageAspect": _aspect_ratio(stored.width, stored.height),
        "origin": "human",
        "createdBy": caller.user_id,
    }
    if body.sourceAssetId:
        record["sourceAssetId"] = body.sourceAssetId
    if body.crop:
        record["crop"] = body.crop
    if attribution:
        record["attribution"] = attribution

    try:
        collection, replaced_key = service.set_cover_art(
            collection_id, caller, slot=slot, record=record
        )
    except Exception:
        # Authorization or a write failure. The bytes are already stored and
        # nothing will ever reference them, and the lifecycle rule only reclaims
        # what is TAGGED — so an untagged orphan would live forever.
        mark_superseded(bucket=bucket, key=stored.key)
        raise

    # Only now is the previous object genuinely unreferenced. Skip when the key is
    # unchanged: identical bytes produce the same content-addressed key, so tagging
    # it would schedule the current cover for deletion.
    if replaced_key and replaced_key != stored.key:
        mark_superseded(bucket=bucket, key=replaced_key)

    return json_response(service.present(collection, caller))


@app.delete("/collections/<collection_id>/cover-art/<slot>")
@tracer.capture_method
def delete_cover_art(collection_id: str, slot: str):
    """Clear a slot. The object is TAGGED, not deleted — recoverable for 30 days."""
    validate_slot(slot)

    service = build_service()
    caller = build_caller()

    collection, dropped_key = service.clear_cover_art(collection_id, caller, slot=slot)
    if dropped_key:
        mark_superseded(bucket=_display_bucket(), key=dropped_key)

    return json_response(service.present(collection, caller))
