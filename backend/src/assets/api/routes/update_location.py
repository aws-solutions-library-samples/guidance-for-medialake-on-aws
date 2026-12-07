"""PATCH /assets/<asset_id>/locations/<location_id> — per-Location storage state.

The ``change`` discriminator selects storage-class / storage-status / mark-deleted.
After the Location update the per-Representation and per-Asset
``effective_storage_class`` roll up (same-partition) and EffectiveStorageClassChanged
is emitted. ``locId`` is unique within the asset partition, so the owning
Representation/Component are resolved from it (no repId/compId on the wire).
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.deletion_reconcile import classify_change, sequencer_is_stale
from domain.events import (
    AssetFileDeleteMarkerCreated,
    EffectiveStorageClassChanged,
    RepresentationVersionPruned,
)
from domain.models import LocationChange, PatchLocationRequest
from domain.placement_requests import current_locations
from domain.services import reconcile_source_deletion
from domain.source_renditions import (
    READ_ONLY_MESSAGE,
    SOURCE_RENDITION_READ_ONLY,
    is_rendition_location,
)
from domain.storage_service import location_updates_for_change, recompute_effective_storage
from domain.tiering_followups import followups_for
from domain.versions import remove_object_version
from handler import app, logger, tracer
from infra import tier_commands
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import error_response
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.patch("/assets/<asset_id>/locations/<location_id>")
@tracer.capture_method
def patch_location(asset_id: str, location_id: str):
    """Update one Location's storage state and roll up effective_storage_class."""
    ctx = get_current_context()
    body = parse_request_body(app, PatchLocationRequest)

    loc = _repository.find_location_in_asset(ctx.tenant_id, asset_id, location_id)
    if loc is None:
        raise NotFoundError(f"Location {location_id} not found on asset {asset_id}")
    if is_rendition_location(loc):
        # A rendition location describes what the source holds and is always
        # available; the identity location stays patchable.
        return error_response(409, SOURCE_RENDITION_READ_ONLY, READ_ONLY_MESSAGE)

    rep_id = loc["representation_id"]
    comp_id = loc["component_id"]

    # Ordering safety: drop an out-of-order or duplicate storage event so a
    # stale delete/undelete pair cannot leave the Asset in the wrong state.
    if body.sequencer and sequencer_is_stale(body.sequencer, loc.get("last_sequencer")):
        return json_response(data={"locationId": location_id, "skipped": "out_of_order_sequencer"})

    if body.change == LocationChange.VERSION_REMOVED:
        return _version_removed(ctx, asset_id, loc, body)

    _repository.update_location(
        ctx.tenant_id,
        asset_id,
        rep_id,
        comp_id,
        location_id,
        location_updates_for_change(body),
    )

    rollup = recompute_effective_storage(_repository, tenant_id=ctx.tenant_id, asset_id=asset_id)

    publish_event(
        EffectiveStorageClassChanged(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            asset_effective_storage_class=rollup["asset_class"],
            asset_effective_storage_status=rollup["asset_status"],
            representation_effective_storage_class=rollup["rep_effective"].get(rep_id),
            triggering_location_id=location_id,
        )
    )

    _tiering_followups(ctx, asset_id, loc, body)

    if body.change == LocationChange.MARK_DELETED:
        publish_event(
            AssetFileDeleteMarkerCreated(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                component_id=comp_id,
                location_id=location_id,
                can_restore=bool(body.can_restore) if body.can_restore is not None else True,
            )
        )

    # Event-driven deletion reconciliation: tombstone the Asset when
    # its last source_original Location's bytes are gone, or un-tombstone it when a
    # delete-marker'd object reappears. Evaluated against the POST-change tree.
    change_kind = classify_change(
        change=body.change.value, status=body.status.value if body.status else None
    )
    reconcile_result = reconcile_source_deletion(
        _repository,
        ctx.tenant_id,
        asset_id,
        ctx.user_id,
        representations=_repository.list_representations(ctx.tenant_id, asset_id),
        # A superseded Location holds a previous version's bytes: it must not keep an
        # asset alive whose current bytes are gone.
        locations=[
            loc
            for loc in _repository.list_locations(ctx.tenant_id, asset_id)
            if loc.get("storage_status") != "superseded"
        ],
        change_kind=change_kind,
    )
    publish_committed(reconcile_result)

    return json_response(
        data={
            "locationId": location_id,
            "representationId": rep_id,
            "componentId": comp_id,
            "representationEffectiveStorageClass": rollup["rep_effective"].get(rep_id),
            "assetEffectiveStorageClass": rollup["asset_class"],
            "assetEffectiveStorageStatus": rollup["asset_status"],
        }
    )


def _tiering_followups(ctx, asset_id: str, loc: dict, body: PatchLocationRequest) -> None:
    """Complete, expire or continue the representation's tiering request.

    The Worker's PATCH is the completion signal: a ``restore_completed`` completes a
    retrieval (``ArchiveRetrievalCompleted``) or, for a warmer placement, means the
    object can now be copied (``copy_class`` is re-sent); a ``storage-class`` change that
    reaches the target completes a placement (``StorageTierChanged``). Best-effort: a
    bookkeeping failure must never fail the Worker's PATCH.
    """
    rep_id = loc["representation_id"]
    try:
        request = _repository.get_placement_request(ctx.tenant_id, asset_id, rep_id)
        if not request:
            return
        now = utc_iso()
        plan = followups_for(
            request,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            rep_locations=current_locations(
                rep_id, _repository.list_locations(ctx.tenant_id, asset_id)
            ),
            change=body.change.value,
            status=body.status.value if body.status else None,
            now_iso=now,
        )
        for event in plan.events:
            publish_event(event)
        if plan.settle:
            _repository.settle_placement_request(
                ctx.tenant_id,
                asset_id,
                rep_id,
                request_id=str(request["request_id"]),
                updates=plan.settle,
            )
        if plan.close:
            _repository.close_placement_request(
                ctx.tenant_id, asset_id, rep_id, request_id=str(request["request_id"])
            )
        if plan.resend_copy:
            tier_commands.request_tier_object(
                ctx.tenant_id,
                connector_id=str(request.get("connector_id") or ""),
                body={
                    "command": "copy_class",
                    "key": request.get("key") or loc.get("key"),
                    "objectVersionId": request.get("object_version_id"),
                    "storageClass": request.get("target_class"),
                    "assetId": asset_id,
                    "representationId": rep_id,
                    "requestId": request.get("request_id"),
                },
            )
    except Exception:  # noqa: BLE001 — the storage fact is recorded; bookkeeping is best-effort
        logger.exception(
            "tiering follow-up failed", extra={"asset_id": asset_id, "representation_id": rep_id}
        )


def _version_removed(ctx, asset_id: str, loc: dict, body: PatchLocationRequest):
    """One object version is gone; the object (and the asset) remain.

    Not a storage-status change: the Location keeps its status, nothing is
    tombstoned, and no restore is announced. The version row(s) for that object
    version lose their bytes. When it was the version being served the catalog does
    not guess which bytes storage serves now: the next storage event for the key
    registers them.
    """
    rep_id = loc["representation_id"]
    result = remove_object_version(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        rep_id=rep_id,
        location=loc,
        object_version_id=str(body.object_version_id),
    )
    if body.sequencer:
        _repository.update_location(
            ctx.tenant_id,
            asset_id,
            rep_id,
            loc["component_id"],
            loc["location_id"],
            {"last_sequencer": body.sequencer},
        )
    if result["marked"]:
        publish_event(
            RepresentationVersionPruned(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                versions=result["marked"],
                reason="object_removed",
                object_version_id=str(body.object_version_id),
            )
        )
    return json_response(
        data={
            "locationId": loc["location_id"],
            "change": LocationChange.VERSION_REMOVED.value,
            "markedVersions": result["marked"],
            "currentRemoved": result["current_removed"],
        }
    )
