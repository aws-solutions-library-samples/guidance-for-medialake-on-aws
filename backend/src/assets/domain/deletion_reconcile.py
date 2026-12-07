"""Event-driven deletion reconciliation for connector-sourced storage changes.

When a connector reports a per-Location storage change (delete marker, byte removal, or
reappearance), the Asset must mirror the bucket's visible state:

- **Last** ``source/original`` Location's bytes gone → the Asset is soft-tombstoned. A
  delete marker tombstone is **reversible** and purge-exempt; genuine byte removal is
  **purgeable**.
- **Non-last** ``source/original`` Location removed → only that Location changes; the Asset
  stays active (Media-Lake-owned *derived* Locations never keep an Asset alive).
- A delete marker **removed** (the object reappears) → the Asset is un-tombstoned if it was
  tombstoned *solely* due to a delete marker.

Pure — no I/O. The caller supplies the POST-change tree (Representations for the
``source/original`` purpose + Locations for storage status) and the current Asset state.
"""

from __future__ import annotations

from enum import StrEnum

from domain.lifecycle import LifecycleState, TrashCause
from domain.models import StorageStatus
from domain.purposes import SOURCE_ORIGINAL

# Storage statuses where the source bytes are NOT present/visible at a Location.
_GONE = frozenset({StorageStatus.DELETE_MARKER.value, StorageStatus.DELETED.value})

# The cause recorded on a tombstone, so a later reappearance only un-tombstones a
# delete-marker tombstone (never one caused by genuine byte removal).
# These are the lifecycle trash causes, so the cause stored in ``lifecycle.cause`` is
# what this module compares against.
TOMBSTONE_CAUSE_DELETE_MARKER = TrashCause.SOURCE_DELETE_MARKER.value
TOMBSTONE_CAUSE_BYTE_REMOVAL = TrashCause.SOURCE_DELETED.value


class ChangeKind(StrEnum):
    """Classification of a per-Location storage change for reconciliation."""

    DELETE_MARKER = "delete_marker"  # reversible hide (S3 delete marker on latest version)
    BYTE_REMOVAL = "byte_removal"  # genuine byte removal (versioned delete / lifecycle expiry)
    REAPPEARED = "reappeared"  # object visible again (delete marker removed)
    OTHER = "other"  # storage-class / restore-lifecycle — not a deletion signal


class ReconcileAction(StrEnum):
    NONE = "none"
    TOMBSTONE_REVERSIBLE = "tombstone_reversible"  # delete marker — purge-exempt
    TOMBSTONE_PURGEABLE = "tombstone_purgeable"  # byte removal — purge-eligible
    RESTORE = "restore"  # delete marker removed → un-tombstone


def classify_change(*, change: str, status: str | None) -> ChangeKind:
    """Map a PATCH ``change`` + ``status`` to a deletion ChangeKind."""
    if change == "mark-deleted":
        return ChangeKind.BYTE_REMOVAL
    if change == "storage-status":
        if status == StorageStatus.DELETE_MARKER.value:
            return ChangeKind.DELETE_MARKER
        if status == StorageStatus.DELETED.value:
            return ChangeKind.BYTE_REMOVAL
        if status == StorageStatus.AVAILABLE.value:
            return ChangeKind.REAPPEARED
    return ChangeKind.OTHER


def _source_original_rep_ids(representations: list[dict]) -> set[str]:
    ids: set[str] = set()
    for rep in representations:
        if SOURCE_ORIGINAL in (rep.get("purposes") or []):
            rid = rep.get("representation_id") or rep.get("rep_id")
            if rid:
                ids.add(rid)
    return ids


def _live_source_original(source_reps: set[str], locations: list[dict]) -> bool:
    for loc in locations:
        if loc.get("representation_id") in source_reps:
            status = str(loc.get("storage_status") or StorageStatus.AVAILABLE.value)
            if status not in _GONE:
                return True
    return False


def has_live_source_original(representations: list[dict], locations: list[dict]) -> bool:
    """True if any ``source/original`` Location still has present bytes (not gone).

    A missing ``storage_status`` defaults to ``available`` (a freshly-ingested Location).
    """
    return _live_source_original(_source_original_rep_ids(representations), locations)


def reconcile(
    *,
    representations: list[dict],
    locations: list[dict],
    change_kind: ChangeKind,
    asset_status: str,
    tombstone_cause: str | None,
) -> ReconcileAction:
    """Decide the Asset-level action after a per-Location storage change.

    ``locations`` reflect the POST-change tree state. ``asset_status`` / ``tombstone_cause``
    are the current Asset core. Idempotent: an already-deleted Asset is not re-tombstoned,
    and a non-delete-marker tombstone is never auto-restored.
    """
    is_deleted = asset_status in (LifecycleState.TRASHED, LifecycleState.PURGING)
    source_reps = _source_original_rep_ids(representations)
    live = _live_source_original(source_reps, locations)

    if change_kind == ChangeKind.REAPPEARED:
        if is_deleted and tombstone_cause == TOMBSTONE_CAUSE_DELETE_MARKER and live:
            return ReconcileAction.RESTORE
        return ReconcileAction.NONE

    if change_kind in (ChangeKind.DELETE_MARKER, ChangeKind.BYTE_REMOVAL):
        # Only a source_original removal tombstones. No source_original reps, a live one
        # remaining, or an already-tombstoned Asset → no action.
        if not source_reps or live or is_deleted:
            return ReconcileAction.NONE
        return (
            ReconcileAction.TOMBSTONE_REVERSIBLE
            if change_kind == ChangeKind.DELETE_MARKER
            else ReconcileAction.TOMBSTONE_PURGEABLE
        )

    return ReconcileAction.NONE


def sequencer_is_stale(incoming: str | None, last_applied: str | None) -> bool:
    """True if an S3 ``sequencer`` is older-or-equal to the last applied one (out-of-order/dup).

    S3 sequencers are hex strings that increase monotonically per key; comparing them as
    integers gives correct ordering regardless of length. Absent tokens never gate.
    """
    if not incoming or not last_applied:
        return False
    try:
        return int(incoming, 16) <= int(last_applied, 16)
    except (ValueError, TypeError):
        return False
