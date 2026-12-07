"""Event-driven deletion reconciliation."""

from __future__ import annotations

from assets.domain.deletion_reconcile import (
    TOMBSTONE_CAUSE_BYTE_REMOVAL,
    TOMBSTONE_CAUSE_DELETE_MARKER,
    ChangeKind,
    ReconcileAction,
    classify_change,
    has_live_source_original,
    reconcile,
    sequencer_is_stale,
)

# A source_original representation + a derived one.
_REPS = [
    {"representation_id": "rep-src", "purposes": ["source/original"]},
    {"representation_id": "rep-derived", "purposes": ["proxy"]},
]


def _loc(rep_id, status="available", loc_id="l1"):
    return {"location_id": loc_id, "representation_id": rep_id, "storage_status": status}


class TestClassifyChange:
    def test_mark_deleted_is_byte_removal(self):
        assert classify_change(change="mark-deleted", status=None) == ChangeKind.BYTE_REMOVAL

    def test_storage_status_variants(self):
        assert (
            classify_change(change="storage-status", status="delete_marker")
            == ChangeKind.DELETE_MARKER
        )
        assert classify_change(change="storage-status", status="deleted") == ChangeKind.BYTE_REMOVAL
        assert classify_change(change="storage-status", status="available") == ChangeKind.REAPPEARED
        assert (
            classify_change(change="storage-status", status="restore_completed") == ChangeKind.OTHER
        )

    def test_storage_class_is_other(self):
        assert classify_change(change="storage-class", status=None) == ChangeKind.OTHER


class TestLiveSourceOriginal:
    def test_derived_location_never_counts(self):
        # Only a derived Location is available; no live source_original.
        locs = [_loc("rep-src", "deleted"), _loc("rep-derived", "available", "l2")]
        assert has_live_source_original(_REPS, locs) is False

    def test_available_source_original_is_live(self):
        assert has_live_source_original(_REPS, [_loc("rep-src", "available")]) is True

    def test_missing_status_defaults_available(self):
        assert has_live_source_original(_REPS, [{"representation_id": "rep-src"}]) is True


class TestReconcile:
    def test_last_source_byte_removal_tombstones_purgeable(self):
        action = reconcile(
            representations=_REPS,
            locations=[_loc("rep-src", "deleted")],
            change_kind=ChangeKind.BYTE_REMOVAL,
            asset_status="active",
            tombstone_cause=None,
        )
        assert action == ReconcileAction.TOMBSTONE_PURGEABLE

    def test_last_source_delete_marker_tombstones_reversible(self):
        action = reconcile(
            representations=_REPS,
            locations=[_loc("rep-src", "delete_marker")],
            change_kind=ChangeKind.DELETE_MARKER,
            asset_status="active",
            tombstone_cause=None,
        )
        assert action == ReconcileAction.TOMBSTONE_REVERSIBLE

    def test_non_last_source_original_stays_active(self):
        # One source_original Location gone, another still available → no tombstone.
        locs = [_loc("rep-src", "deleted", "l1"), _loc("rep-src", "available", "l2")]
        action = reconcile(
            representations=_REPS,
            locations=locs,
            change_kind=ChangeKind.BYTE_REMOVAL,
            asset_status="active",
            tombstone_cause=None,
        )
        assert action == ReconcileAction.NONE

    def test_derived_location_does_not_keep_asset_alive(self):
        # Only a derived Location remains → the last source_original removal still tombstones.
        locs = [_loc("rep-src", "deleted", "l1"), _loc("rep-derived", "available", "l2")]
        action = reconcile(
            representations=_REPS,
            locations=locs,
            change_kind=ChangeKind.BYTE_REMOVAL,
            asset_status="active",
            tombstone_cause=None,
        )
        assert action == ReconcileAction.TOMBSTONE_PURGEABLE

    def test_already_deleted_is_idempotent(self):
        action = reconcile(
            representations=_REPS,
            locations=[_loc("rep-src", "deleted")],
            change_kind=ChangeKind.BYTE_REMOVAL,
            asset_status="trashed",
            tombstone_cause=TOMBSTONE_CAUSE_BYTE_REMOVAL,
        )
        assert action == ReconcileAction.NONE

    def test_reappearance_restores_delete_marker_tombstone(self):
        action = reconcile(
            representations=_REPS,
            locations=[_loc("rep-src", "available")],
            change_kind=ChangeKind.REAPPEARED,
            asset_status="trashed",
            tombstone_cause=TOMBSTONE_CAUSE_DELETE_MARKER,
        )
        assert action == ReconcileAction.RESTORE

    def test_reappearance_does_not_restore_byte_removal_tombstone(self):
        # A genuine byte-removal tombstone is NOT auto-restored by a reappearance signal.
        action = reconcile(
            representations=_REPS,
            locations=[_loc("rep-src", "available")],
            change_kind=ChangeKind.REAPPEARED,
            asset_status="trashed",
            tombstone_cause=TOMBSTONE_CAUSE_BYTE_REMOVAL,
        )
        assert action == ReconcileAction.NONE


class TestSequencerOrdering:
    def test_older_sequencer_is_stale(self):
        assert sequencer_is_stale("0055", "00AA") is True

    def test_newer_sequencer_not_stale(self):
        assert sequencer_is_stale("00FF", "00AA") is False

    def test_equal_sequencer_is_stale(self):
        # A duplicate delivery of the same event is a no-op.
        assert sequencer_is_stale("00AA", "00AA") is True

    def test_absent_tokens_never_gate(self):
        assert sequencer_is_stale(None, "00AA") is False
        assert sequencer_is_stale("00AA", None) is False

    def test_different_length_hex_compares_by_value(self):
        # A longer hex sequencer is later even if lexicographically "smaller".
        assert sequencer_is_stale("100", "0FF") is False
        assert sequencer_is_stale("0FF", "100") is True
