"""``PUT``/``DELETE`` an entity's key art — curated presentation art, not an asset.

What this route is for
----------------------
A curator picks an image for an entity, frames it, and it becomes the entity's
poster. The image is stored **inside Media Lake** — in the managed Display bucket,
served through the same CloudFront media plane as everything else — but it is
deliberately **not a catalog asset**. It is never registered as an
Asset/Representation/Location, so the asset indexer never sees it and it cannot
appear in asset search, in a collection, or in an asset count. That exclusion is
structural: there is no filter anywhere that has to keep remembering it.

Why the bytes arrive here instead of through the upload service
--------------------------------------------------------------
``/uploads`` presigns into the connector-watched intake bucket, and that watching
exists precisely to MINT an asset. Anything landing there becomes catalog content.
This route is the opposite requirement, so it takes the bytes directly.

They arrive **base64 in a JSON body**, not as a binary POST. A raw ``image/webp``
body would need that type added to the shared API's ``binary_media_types``, and
that setting is delicate — ``entities/api/routes/maps_proxy.py`` documents a real
bug where API Gateway's base64 decode keyed on content negotiation and returned
undecoded text. Base64 costs a third more bytes on a payload already capped at
2 MiB and touches nothing shared.

The image is cropped and re-encoded IN THE BROWSER before it gets here, so what
arrives is exactly what will be displayed. That is what makes the content hash
meaningful, keeps an imaging library out of this Lambda, and means EXIF is gone by
construction (bytes that still carry EXIF did not come from our cropper, which is
why ``display_art`` refuses them).

Precedence, and the one thing that is easy to get wrong
------------------------------------------------------
Two producers can write a slot: a human, and — later — a portrait-lookup pipeline.
A pipeline may only fill an EMPTY slot. If the current row's ``origin`` is
``human`` the pipeline write is refused with ``ENTITY_ART_HUMAN_CHOICE``, because
silently replacing a curator's poster with a machine's guess is the single worst
thing this feature could do. A human always wins, and may overwrite either.

Replacement is a supersede, not a delete: the previous object is TAGGED and the
Display bucket's lifecycle rule reclaims it 30 days later. Until then the old art
is recoverable, which is what makes an accidental replacement — or a bad entity
merge — undoable.

Attribution is enforced, not advisory
-------------------------------------
If the caller declares ``attributionRequired`` (a CC BY portrait, say) and does
not supply the creator and licence fields, the write is REFUSED. Art that cannot
be credited can never reach a screen, which is a much stronger guarantee than a
UI that tries to render a credit line and finds nothing there.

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
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import patch_written_events
from domain.metadata_enforcement import MetadataGrantDenied, assert_write_grant
from domain.metadata_service import apply_metadata_patch
from domain.write_errors import ConditionFailed, EntityWriteError
from handler import app, tracer
from infra.display_art_repository import (
    ORIGIN_HUMAN,
    ORIGIN_PIPELINE,
    DisplayArtRepository,
)
from infra.entity_writes import EntityWrite
from infra.execution_verifier import PipelineExecutionVerifier
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import EntityRepository, entity_type_partition_order
from infra.schema_validator_adapter import CompiledSchemaValidator
from pydantic import ConfigDict, Field
from routes._provenance import activity_context

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.display_art import (
    MAX_BYTES,
    SLOT_ASPECTS,
    clear_superseded,
    mark_superseded,
    store_art,
    validate_slot,
)
from shared_utilities.exceptions import ValidationError
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.models import BaseRequest
from shared_utilities.namespace_governance import NamespaceNotGoverned, NamespaceNoUsableMajor
from shared_utilities.schema_client import SchemaUnavailableError

logger = Logger(child=True)

_repository = EntityRepository()
_art_repository = DisplayArtRepository()
_execution_verifier = PipelineExecutionVerifier()
_validator = CompiledSchemaValidator()
_write_mode_resolver = NamespaceConfigWriteModeResolver()

#: ``ownerType`` segment of the object key. A constant rather than the entity's
#: type slug: the key must be stable when an entity's type changes, and the row it
#: belongs to is already addressed by entity id.
OWNER_TYPE = "entity"

#: Fields an attributed work cannot be displayed without. Checked when the caller
#: declares ``attributionRequired``, so an unattributable image is refused at the
#: boundary rather than rendering a blank credit line later.
_REQUIRED_ATTRIBUTION_FIELDS = ("creatorName", "licenseCode", "licenseUrl", "sourcePageUrl")

#: base64 inflates by 4/3; allow a little slack for whitespace and padding before
#: refusing outright, so the error the caller sees is about the IMAGE size rather
#: than an encoding artefact.
_MAX_ENCODED_CHARS = int(MAX_BYTES * 4 / 3) + 1024


class ArtAttribution(BaseRequest):
    """Credit for an externally sourced image.

    Absent for art a user uploaded themselves — they hold the rights, and a
    self-uploaded photo needs no credit line. Present and enforced for anything
    fetched from a licensed source.
    """

    model_config = ConfigDict(extra="forbid")

    creatorName: str | None = Field(default=None, max_length=300)  # noqa: N815 — wire name
    creatorUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    creditLine: str | None = Field(default=None, max_length=500)  # noqa: N815 — wire name
    licenseCode: str | None = Field(default=None, max_length=64)  # noqa: N815 — wire name
    licenseUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    sourcePageUrl: str | None = Field(default=None, max_length=1000)  # noqa: N815 — wire name
    #: Whether the licence obliges us to show a credit. When true the fields above
    #: are mandatory — see ``_REQUIRED_ATTRIBUTION_FIELDS``.
    attributionRequired: bool = False  # noqa: N815 — wire name
    #: What we did to the original. We always crop, and CC BY 4.0 requires
    #: indicating that changes were made, so the client sends this and the detail
    #: page renders it.
    modifications: list[str] = Field(default_factory=list, max_length=8)

    # ---- provenance -------------------------------------------------------
    # Not shown to a viewer. The durable record the person-image report asks for:
    # which source, which of its assets, which person, when the rights were checked,
    # how, and the rights text the decision rested on — so an accepted file can be
    # explained later and everything from one source found for a takedown. All
    # optional, so a human upload (which has none of this) is unaffected, and still
    # under ``extra="forbid"``, so a caller cannot smuggle in anything else.

    #: The source the image came from (``commons``, ``openverse``, ``loc`` …).
    provider: str | None = Field(default=None, max_length=64)
    #: That source's own identifier for the asset.
    providerAssetId: str | None = Field(default=None, max_length=300)  # noqa: N815
    #: Who the image depicts, as an authority id (``wikidata:Q7259``).
    subjectId: str | None = Field(default=None, max_length=100)  # noqa: N815
    #: When the rights were checked, ISO-8601 UTC.
    rightsCheckedAt: str | None = Field(default=None, max_length=40)  # noqa: N815
    #: How they were checked (``first-party``, ``commons-api``, ``landing-page``).
    rightsVerification: str | None = Field(default=None, max_length=32)  # noqa: N815
    #: The verbatim rights statement the decision was made on.
    rightsStatement: str | None = Field(default=None, max_length=500)  # noqa: N815


class KeyArtWriteRequest(BaseRequest):
    """The body of a key-art write.

    ``extra="forbid"``: a stray field here would most likely be a caller trying to
    set provenance the service derives (``origin``, ``createdAt``), and silently
    ignoring it would make the row look authored when it is not.
    """

    model_config = ConfigDict(extra="forbid")

    #: The final, already-cropped image, base64-encoded. Not a URL: this route
    #: does not fetch, because a server-side fetch of a caller-supplied URL is an
    #: SSRF surface and the browser already holds the bytes it just cropped.
    imageBase64: str = Field(min_length=1, max_length=_MAX_ENCODED_CHARS)  # noqa: N815

    #: The master-pixel rect the crop came from, recorded so a later re-crop can
    #: open with the previous framing. Nothing renders it — the stored bytes are
    #: already cropped.
    crop: dict[str, Any] | None = None

    #: Set when the art was baked from an asset already in the library, so the
    #: provenance row can say where the pixels came from. Not a link, and not a
    #: reference the renderer follows.
    sourceAssetId: str | None = Field(default=None, max_length=256)  # noqa: N815 — wire name

    attribution: ArtAttribution | None = None

    #: The node run proposing this art, for an UNATTENDED write. Its presence is a
    #: claim, not an authorization: the run is verified against the pipelines
    #: domain, never trusted from the body. A human's save never sends it.
    createdByRunId: str | None = Field(default=None, max_length=128)  # noqa: N815 — wire name


def _error(status: int, code: str, message: str, **extra: Any) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": code, "message": message, **extra}}, default=str),
    )


def _key_art_target(tenant_id: str, entity_type_id: str) -> tuple[str, str] | None:
    """Resolve ``(namespace, field)`` the art path is written to, or ``None``.

    The namespace is the type's bound schema id, because the metadata route's
    top-level keys ARE namespaces. The field is the type's Presentation
    ``thumbnail_field`` — the same pointer ``resolve_entity_art`` reads back, so
    read and write agree by construction rather than by a shared guess at the name.

    ``None`` means this type declares no key-art field, which is a real answer for
    a type imported as a V2 block (the V2 block presentation model carries no
    ``thumbnail_field``) — not an error to retry.
    """
    for partition in entity_type_partition_order(tenant_id):
        for row in _repository.list_entity_types(partition):
            if row.get("entity_type_id") != entity_type_id:
                continue
            namespace = row.get("source_schema_id")
            field = row.get("thumbnail_field")
            if namespace and field:
                return str(namespace), str(field)
            return None
    return None


def _decode_image(encoded: str) -> bytes:
    """Decode the base64 body, refusing anything that is not valid base64.

    ``validate=True`` matters: without it Python silently discards characters
    outside the alphabet, so a truncated or corrupted upload would decode to
    *something* and fail later as an unrecognised image format — a much more
    confusing error than the transport problem it actually is.
    """
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(
            f"imageBase64 is not valid base64: {exc}", field="imageBase64"
        ) from exc


def _validate_attribution(attribution: ArtAttribution | None) -> dict[str, Any] | None:
    """Return the attribution to store, or raise if it cannot be displayed.

    The rule this enforces: if a licence requires credit, we must hold the credit
    BEFORE the image can be shown. Enforcing it at the write means every attributed
    image on every surface has a complete credit available — the UI never has to
    decide what to do with half of one.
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


@app.get("/entities/art-credits")
@tracer.capture_method
def list_art_credits():
    """Every piece of curated art in the tenant, with its credit.

    This exists because attribution is an OBLIGATION, not a decoration. A CC BY
    image must be credited where a viewer can reach it, and a per-entity popover
    alone is a weak answer: it is only reachable by someone who already navigated
    to that entity and noticed the affordance. One page listing every attributed
    image gives the obligation a single, auditable home — and gives an operator a
    way to answer "what licensed material are we displaying?" without opening every
    record.

    Registered as a LITERAL route and imported before ``get_entity`` on purpose: a
    dynamic ``/entities/<entity_id>`` matcher registered first would swallow this
    and look up an entity named ``art-credits``.

    Query parameters:
        attributedOnly: ``true`` (default) returns only art that carries an
            attribution block — the set with a credit to honour. ``false`` returns
            everything, which is what an operator auditing provenance wants.

    The read is BOUNDED (``TENANT_ART_SCAN_LIMIT``). ``hasMore`` in the response
    says the register is truncated, so the client can tell the user rather than
    presenting a partial list as the complete one — understating what we display is
    the failure mode that actually matters for a compliance register.
    """
    ctx = get_current_context()
    attributed_only = (
        str(app.current_event.get_query_string_value("attributedOnly", "true")).lower() != "false"
    )

    rows, has_more = _art_repository.list_for_tenant(ctx.tenant_id)
    credits = [_credit_view(row) for row in rows if not attributed_only or row.get("attribution")]
    # Newest first: the most recent choice is the one most likely to be under
    # review. Sorted here rather than by the key, because the sort key is the
    # entity id and slot — a stable address, deliberately not a timeline.
    credits.sort(key=lambda item: str(item.get("createdAt") or ""), reverse=True)
    return json_response({"items": credits, "total": len(credits), "hasMore": has_more})


@app.get("/entities/<entity_id>/key-art")
@tracer.capture_method
def get_key_art(entity_id: str):
    """The entity's art for every slot, including its credit.

    A dedicated read rather than a field on the entity detail response: the
    attribution block is only needed by the surface that displays a credit, and
    entity detail is on the hot path for every card and every page open.
    """
    ctx = get_current_context()
    rows = _art_repository.list_for_entity(ctx.tenant_id, entity_id)
    return json_response(
        {"entityId": entity_id, "slots": {str(row["slot"]): _art_view(row) for row in rows}}
    )


@app.put("/entities/<entity_id>/key-art/<slot>")
@tracer.capture_method
def write_key_art(entity_id: str, slot: str):
    ctx = get_current_context()
    req = parse_request_body(app, KeyArtWriteRequest)

    validate_slot(slot)

    entity = _repository.get(ctx.tenant_id, entity_id)
    if entity is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    target = _key_art_target(ctx.tenant_id, str(entity.get("entity_type_id") or ""))
    if target is None:
        return _error(
            422,
            "ENTITY_ART_UNSUPPORTED",
            f"Entity type '{entity.get('entity_type_id')}' declares no key-art field, "
            "so it cannot carry presentation art.",
        )
    namespace, field = target

    # AUTHORITY, in one of two forms, before anything is stored. Same trust
    # boundary as the location and versioned-metadata routes: a human's save clears
    # their own write grant on the namespace; an unattended write rides its
    # pipeline's verified authority, and the run is checked against the pipelines
    # domain rather than believed from the body.
    grants = resolve_effective_grants(ctx)
    pipeline_authority = False
    if req.createdByRunId:
        verification = _execution_verifier.verify(ctx.tenant_id, req.createdByRunId)
        if verification.verified and not verification.production_eligible:
            return _error(
                403,
                "FORBIDDEN",
                f"run {req.createdByRunId} is a test or draft run and may not set "
                "an entity's key art",
            )
        pipeline_authority = verification.production_eligible

    if not pipeline_authority:
        try:
            assert_write_grant(
                grants,
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="entity",
            )
        except MetadataGrantDenied as exc:
            return _error(403, "FORBIDDEN", str(exc))

    # HUMAN PRECEDENCE. A pipeline fills an empty slot; it never replaces a choice
    # a person made. Checked after authority so a caller with no grant learns that
    # first, and before any bytes are stored so a refused write leaves nothing
    # behind.
    existing = _art_repository.get(ctx.tenant_id, entity_id, slot)
    if pipeline_authority and existing and existing.get("origin") == ORIGIN_HUMAN:
        return _error(
            409,
            "ENTITY_ART_HUMAN_CHOICE",
            f"the {slot} art was set by a person; an automated producer may only "
            "fill an empty slot",
            currentMediaPath=existing.get("media_path"),
        )

    data = _decode_image(req.imageBase64)
    attribution = _validate_attribution(req.attribution)
    origin = ORIGIN_PIPELINE if pipeline_authority else ORIGIN_HUMAN

    stored = store_art(
        bucket=_display_bucket(),
        tenant_id=ctx.tenant_id,
        owner_type=OWNER_TYPE,
        owner_id=entity_id,
        slot=slot,
        data=data,
    )

    # The new object may be one the caller superseded earlier and has now chosen
    # again — reachable because keys are content-addressed. Clear the tag or the
    # lifecycle rule would delete the art we are about to point at.
    clear_superseded(bucket=_display_bucket(), key=stored.key)

    # ONE transaction: the metadata version and alias that make the art
    # visible, the ``ART#`` row, its register row and the Activity commit together
    # or not at all. A write that fails validation, editability or the grant check
    # never reaches the commit, so it leaves no active art row behind, only the S3
    # object, which is tagged below.
    write_ctx = activity_context(ctx)
    staged: dict[str, Any] = {}

    def add_art_rows(write: EntityWrite) -> None:
        staged["row"] = _art_repository.stage_put(
            write,
            ctx.tenant_id,
            entity_id,
            slot,
            object_key=stored.key,
            media_path=stored.media_path,
            content_type=stored.content_type,
            content_hash=stored.content_hash,
            size_bytes=stored.size_bytes,
            width=stored.width,
            height=stored.height,
            origin=origin,
            created_by=ctx.user_id,
            created_by_run_id=req.createdByRunId,
            source_asset_id=req.sourceAssetId,
            crop=req.crop,
            attribution=attribution,
            ctx=write_ctx.child(1),
        )

    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            patch={namespace: {field: stored.media_path}},
            user_id=ctx.user_id,
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=grants,
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            scope="entity",
            pipeline_authority=pipeline_authority,
            ctx=write_ctx.child(2),
            # The indexer refreshes the card's pre-resolved art from this event.
            events_for=patch_written_events(ctx.tenant_id, entity_id, ctx.user_id),
            extend=add_art_rows,
        )
    except MetadataGrantDenied as exc:
        _abandon(stored.key)
        return _error(403, "FORBIDDEN", str(exc))
    except (EntityWriteError, ConditionFailed):
        # The transaction did not commit, so no row names this object.
        _abandon(stored.key)
        raise
    except (NamespaceNotGoverned, NamespaceNoUsableMajor, SchemaUnavailableError):
        # The namespace rule refused the write (422/503); the object it would have named
        # is unreferenced.
        _abandon(stored.key)
        raise

    if not result.ok:
        _abandon(stored.key)
        return _error(
            422,
            "ENTITY_VALIDATION_FAILED",
            "Key art failed in-process schema validation",
            validationErrors=result.validation_errors,
        )

    # Only now is the previous object genuinely unreferenced. Tagging it starts the
    # retention clock; it stays recoverable until the lifecycle rule reclaims it.
    _supersede_previous(existing, stored.key)

    return json_response(
        {
            "entityId": entity_id,
            "slot": slot,
            "art": _art_view(staged["row"]),
            # The governed write's own outcome, forwarded rather than swallowed.
            #
            # A namespace in ``review`` write mode PARKS the write as a candidate:
            # the request succeeds, the art is stored, and the production mirror
            # does NOT move — so the poster on screen is unchanged. Reporting a
            # bare 200 would tell the caller the opposite of the truth, which is
            # exactly the bug the old client-side picker had and had fixed. The
            # client reads ``results[].state`` to say "saved, pending approval"
            # instead of "updated".
            "complianceStatus": result.compliance_status.value,
            "results": result.results,
        }
    )


@app.delete("/entities/<entity_id>/key-art/<slot>")
@tracer.capture_method
def delete_key_art(entity_id: str, slot: str):
    """Clear a slot: empty the field, drop the row, tag the object.

    The field is cleared with an empty string rather than removed, because that is
    what every reader already treats as "no key art" (``resolve_binding`` and the
    client resolver both test for a non-blank string). A removal would be a second
    representation of the same state.
    """
    ctx = get_current_context()
    validate_slot(slot)

    entity = _repository.get(ctx.tenant_id, entity_id)
    if entity is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    target = _key_art_target(ctx.tenant_id, str(entity.get("entity_type_id") or ""))
    if target is None:
        return _error(
            422,
            "ENTITY_ART_UNSUPPORTED",
            f"Entity type '{entity.get('entity_type_id')}' declares no key-art field.",
        )
    namespace, field = target

    grants = resolve_effective_grants(ctx)
    try:
        assert_write_grant(
            grants,
            namespace,
            grant_tenant_id=ctx.tenant_id,
            resource_tenant_id=ctx.tenant_id,
            scope="entity",
        )
    except MetadataGrantDenied as exc:
        return _error(403, "FORBIDDEN", str(exc))

    existing = _art_repository.get(ctx.tenant_id, entity_id, slot)
    write_ctx = activity_context(ctx)

    def remove_art_rows(write: EntityWrite) -> None:
        _art_repository.stage_delete(write, ctx.tenant_id, entity_id, slot, ctx=write_ctx.child(2))

    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            patch={namespace: {field: ""}},
            user_id=ctx.user_id,
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=grants,
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            scope="entity",
            ctx=write_ctx.child(1),
            events_for=patch_written_events(ctx.tenant_id, entity_id, ctx.user_id),
            # Clear the pointer and drop the art rows in ONE transaction.
            extend=remove_art_rows if existing else None,
        )
    except MetadataGrantDenied as exc:
        return _error(403, "FORBIDDEN", str(exc))

    if not result.ok:
        return _error(
            422,
            "ENTITY_VALIDATION_FAILED",
            "Clearing key art failed in-process schema validation",
            validationErrors=result.validation_errors,
        )

    if existing:
        _supersede_previous(existing, None)

    return json_response({"entityId": entity_id, "slot": slot, "art": None})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _display_bucket() -> str:
    """The Display bucket name from the environment.

    Read per call rather than bound at import: a module-level lookup would make
    importing this route fail on a deployment where the variable is absent, taking
    every other entity route down with it.
    """
    bucket = os.environ.get("DISPLAY_BUCKET", "").strip()
    if not bucket:
        raise ValidationError(
            "presentation art is not configured on this deployment (DISPLAY_BUCKET unset)"
        )
    return bucket


def _abandon(key: str) -> None:
    """Tag a just-stored object the write then failed to reference.

    Without this the object is an orphan nothing will ever point at or reclaim —
    the lifecycle rule only expires what is tagged. Best-effort: the request is
    already failing and a bookkeeping error must not change which error the caller
    sees.
    """
    mark_superseded(bucket=_display_bucket(), key=key)


def _supersede_previous(existing: dict[str, Any] | None, new_key: str | None) -> None:
    """Start the retention clock on the art a write replaced.

    Nothing to do when the previous row pointed at the SAME object: storing
    identical bytes yields the same content-addressed key, so tagging it would
    schedule the current art for deletion.
    """
    if not existing:
        return
    previous_key = str(existing.get("object_key") or "")
    if not previous_key or previous_key == new_key:
        return
    mark_superseded(bucket=_display_bucket(), key=previous_key)


def _credit_view(row: dict[str, Any]) -> dict[str, Any]:
    """One row as the credits surface reads it.

    Carries the OWNER as well as the art, because a credit list is only useful if
    you can get from the credit back to the thing displaying it.
    """
    view = _art_view(row)
    view["entityId"] = row.get("entity_id")
    view["objectKey"] = row.get("object_key")
    return view


def _aspect_ratio(width: int, height: int) -> str | None:
    """The stored image's own aspect as a reduced ``w:h`` string.

    Distinct from the slot's aspect on purpose — see :func:`_art_view`.
    """
    if width <= 0 or height <= 0:
        return None
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def _art_view(row: dict[str, Any]) -> dict[str, Any]:
    """The art as the client reads it back.

    Two aspect fields, because they answer different questions and conflating them
    was misleading:

    * ``aspect`` is the shape the UI RESERVES for the slot. Echoed from the slot
      vocabulary rather than measured, so a one-pixel rounding difference in the
      bake cannot change how the frame is laid out.
    * ``imageAspect`` is the shape the stored pixels ACTUALLY are.

    They agree for anything the browser baked, which crops to the slot. They can
    disagree for an API-written image, because this service deliberately does not
    crop — the caller supplies final bytes. Reporting only ``aspect`` meant a
    1200x1600 image stored in the ``square`` slot came back claiming ``1:1``
    alongside its real ``width``/``height``, which is a self-contradictory record
    and would mis-lay-out any consumer that trusted it. Both are now stated, so a
    reader can tell a framed image from a mismatched one.
    """
    width, height = SLOT_ASPECTS[str(row["slot"])]
    stored_width = int(row["width"])
    stored_height = int(row["height"])
    view: dict[str, Any] = {
        "mediaPath": row["media_path"],
        "slot": row["slot"],
        "aspect": f"{width}:{height}",
        "imageAspect": _aspect_ratio(stored_width, stored_height),
        "contentType": row["content_type"],
        "width": stored_width,
        "height": stored_height,
        "origin": row["origin"],
        "createdAt": row["created_at"],
        "createdBy": row.get("created_by"),
    }
    if row.get("source_asset_id"):
        view["sourceAssetId"] = row["source_asset_id"]
    if row.get("attribution"):
        view["attribution"] = row["attribution"]
    if row.get("crop"):
        view["crop"] = row["crop"]
    return view
