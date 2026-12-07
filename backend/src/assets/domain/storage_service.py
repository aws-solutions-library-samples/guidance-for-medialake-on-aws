"""Per-Location storage state + effective_storage_class rollup (design spec).

``storage_class`` is physical per-Location. It rolls up to two stored fields: a
per-Representation ``effective_storage_class`` (typically uniform within a rep)
and a per-Asset worst-case ``effective_storage_class``. Both are record fields +
OpenSearch facets (NOT a GSI). Pure orchestration over the repository.
"""

from __future__ import annotations

from collections import defaultdict

from domain.models import STORAGE_CLASS_COLDNESS, LocationChange, StorageStatus
from domain.source_renditions import is_rendition_id

from shared_utilities.time_utils import utc_iso

# Worst-to-best ranking for the asset-level effective_storage_status rollup.
_STATUS_SEVERITY = {
    StorageStatus.DELETED: 0,
    StorageStatus.DELETE_MARKER: 1,
    StorageStatus.RESTORE_EXPIRED: 2,
    StorageStatus.RESTORE_INITIATED: 3,
    # Bytes are still arriving: not fetchable, but nothing is lost either.
    StorageStatus.RECEIVING: 3,
    StorageStatus.RESTORE_COMPLETED: 4,
    StorageStatus.AVAILABLE: 5,
}
_DEFAULT_CLASS = "STANDARD"
_DEFAULT_STATUS = StorageStatus.AVAILABLE.value


def _coldest(classes: list[str]) -> str:
    """Worst-case (coldest) storage class across a set (lowest coldness rank)."""
    ranked = [c for c in classes if c]
    if not ranked:
        return _DEFAULT_CLASS
    return min(ranked, key=lambda c: STORAGE_CLASS_COLDNESS.get(c, 99))


def _worst_status(statuses: list[str]) -> str:
    ranked = [s for s in statuses if s]
    if not ranked:
        return _DEFAULT_STATUS
    return min(ranked, key=lambda s: _STATUS_SEVERITY.get(s, 99))


def location_updates_for_change(req) -> dict:
    """Translate a PatchLocationRequest into the Location row field updates."""
    if req.change == LocationChange.STORAGE_CLASS:
        updates = {"storage_class": req.storage_class, "updated_at": utc_iso()}
        if req.access_tier is not None:
            updates["access_tier"] = req.access_tier.upper()
        elif str(req.storage_class).upper() != "INTELLIGENT_TIERING":
            # Leaving Intelligent-Tiering: the access tier describes nothing any more.
            updates["access_tier"] = None
        if req.tier_tag is not None:
            updates["tier_tag"] = req.tier_tag.upper()
        elif req.access_tier is None:
            # The class moved (a lifecycle rule landed, or a copy): nothing is queued now.
            updates["tier_tag"] = None
    elif req.change == LocationChange.STORAGE_STATUS:
        updates = {"storage_status": req.status.value, "updated_at": utc_iso()}
        if req.status == StorageStatus.RESTORE_COMPLETED:
            updates["restore_expiry"] = req.restore_expiry
        elif req.status in (StorageStatus.RESTORE_INITIATED, StorageStatus.RESTORE_EXPIRED):
            updates["restore_expiry"] = None
        if req.object_version_id is not None:
            # On a storage-status change the version id names the DELETE MARKER (or
            # the version a restore concerns), not the object version the Location's
            # bytes are. Stored under its own name so it can never overwrite
            # ``object_version_id``.
            field = (
                "delete_marker_version_id"
                if req.status == StorageStatus.DELETE_MARKER
                else "status_version_id"
            )
            updates[field] = req.object_version_id
        if req.can_restore is not None:
            updates["can_restore"] = req.can_restore
    else:
        # mark-deleted
        updates = {"storage_status": StorageStatus.DELETED.value, "updated_at": utc_iso()}
    # Record the S3 ordering token so a later out-of-order event can be dropped.
    if req.sequencer:
        updates["last_sequencer"] = req.sequencer
    return updates


def recompute_effective_storage(repo, *, tenant_id: str, asset_id: str) -> dict:
    """Recompute per-Representation and per-Asset effective_storage_class/status.

    Persists the rollups (rep META + asset core) and returns
    ``{rep_effective: {repId: class}, asset_class, asset_status}``.
    """
    # A rendition location describes what the source holds, not Media Lake storage:
    # it never enters the rollup, and no rendition gets effective_storage_*. The identity location a rendition holds is the asset's own and counts.
    # A superseded Location holds a previous version's bytes; it says nothing about
    # where the current content is stored.
    locations = [
        loc
        for loc in repo.list_locations(tenant_id, asset_id)
        if not loc.get("rendition_external_id")
        and loc.get("storage_status") != StorageStatus.SUPERSEDED.value
    ]

    by_rep: dict[str, list[dict]] = defaultdict(list)
    for loc in locations:
        by_rep[loc.get("representation_id", "")].append(loc)

    rep_effective: dict[str, str] = {}
    for rep_id, locs in by_rep.items():
        if not rep_id or is_rendition_id(rep_id):
            continue
        rep_class = _coldest([str(loc.get("storage_class", _DEFAULT_CLASS)) for loc in locs])
        rep_status = _worst_status(
            [str(loc.get("storage_status", _DEFAULT_STATUS)) for loc in locs]
        )
        repo.update_representation(
            tenant_id,
            asset_id,
            rep_id,
            {"effective_storage_class": rep_class, "effective_storage_status": rep_status},
        )
        rep_effective[rep_id] = rep_class

    asset_class = _coldest(list(rep_effective.values())) if rep_effective else _DEFAULT_CLASS
    asset_status = _worst_status(
        [str(loc.get("storage_status", _DEFAULT_STATUS)) for loc in locations]
    )
    repo.update_meta_core(
        tenant_id,
        asset_id,
        {"effective_storage_class": asset_class, "effective_storage_status": asset_status},
    )

    return {
        "rep_effective": rep_effective,
        "asset_class": asset_class,
        "asset_status": asset_status,
    }
