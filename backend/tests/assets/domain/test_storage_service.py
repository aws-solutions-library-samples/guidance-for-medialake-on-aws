"""Tests for the effective_storage_class rollup (worst-case across the tree)."""

from domain.models import LocationChange, PatchLocationRequest, StorageStatus
from domain.storage_service import location_updates_for_change, recompute_effective_storage


class _FakeRepo:
    def __init__(self, locations):
        self._locations = locations
        self.rep_updates: dict[str, dict] = {}
        self.core_update: dict | None = None

    def list_locations(self, tenant_id, asset_id):  # noqa: ARG002
        return self._locations

    def update_representation(self, tenant_id, asset_id, rep_id, updates):  # noqa: ARG002
        self.rep_updates[rep_id] = updates

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.core_update = updates
        return updates


def test_asset_rollup_is_worst_case_coldest():
    # rep-1 has a GLACIER copy; rep-2 is all STANDARD. Asset rolls up to GLACIER.
    repo = _FakeRepo(
        [
            {
                "representation_id": "rep-1",
                "storage_class": "STANDARD",
                "storage_status": "available",
            },
            {
                "representation_id": "rep-1",
                "storage_class": "GLACIER",
                "storage_status": "available",
            },
            {
                "representation_id": "rep-2",
                "storage_class": "STANDARD",
                "storage_status": "available",
            },
        ]
    )

    result = recompute_effective_storage(repo, tenant_id="t1", asset_id="a1")

    assert result["rep_effective"]["rep-1"] == "GLACIER"
    assert result["rep_effective"]["rep-2"] == "STANDARD"
    assert result["asset_class"] == "GLACIER"
    assert result["asset_status"] == "available"
    assert repo.core_update["effective_storage_class"] == "GLACIER"


def test_worst_status_rollup():
    repo = _FakeRepo(
        [
            {
                "representation_id": "rep-1",
                "storage_class": "STANDARD",
                "storage_status": "available",
            },
            {
                "representation_id": "rep-1",
                "storage_class": "STANDARD",
                "storage_status": "delete_marker",
            },
        ]
    )
    result = recompute_effective_storage(repo, tenant_id="t1", asset_id="a1")
    assert result["asset_status"] == "delete_marker"


def test_location_updates_for_change():
    cls = location_updates_for_change(
        PatchLocationRequest.model_validate({"change": "storage-class", "storageClass": "GLACIER"})
    )
    assert cls["storage_class"] == "GLACIER"

    status = location_updates_for_change(
        PatchLocationRequest.model_validate(
            {"change": "storage-status", "status": "restore_completed"}
        )
    )
    assert status["storage_status"] == StorageStatus.RESTORE_COMPLETED.value

    marked = location_updates_for_change(
        PatchLocationRequest.model_validate({"change": "mark-deleted"})
    )
    assert marked["storage_status"] == StorageStatus.DELETED.value


def test_mark_deleted_change_enum():
    req = PatchLocationRequest.model_validate({"change": "mark-deleted"})
    assert req.change == LocationChange.MARK_DELETED


def test_access_tier_travels_with_an_intelligent_tiering_class_change():
    into_archive = location_updates_for_change(
        PatchLocationRequest.model_validate(
            {
                "change": "storage-class",
                "storageClass": "INTELLIGENT_TIERING",
                "accessTier": "archive_access",
            }
        )
    )
    assert into_archive["access_tier"] == "ARCHIVE_ACCESS"
    assert "access_tier" not in location_updates_for_change(
        PatchLocationRequest.model_validate(
            {"change": "storage-class", "storageClass": "INTELLIGENT_TIERING"}
        )
    )
    # Leaving Intelligent-Tiering drops the access tier (None removes the attribute).
    left = location_updates_for_change(
        PatchLocationRequest.model_validate({"change": "storage-class", "storageClass": "GLACIER"})
    )
    assert left["access_tier"] is None


def test_restore_expiry_is_recorded_on_completion_and_cleared_otherwise():
    done = location_updates_for_change(
        PatchLocationRequest.model_validate(
            {
                "change": "storage-status",
                "status": "restore_completed",
                "restoreExpiry": "2026-12-21T00:00:00Z",
            }
        )
    )
    assert done["restore_expiry"] == "2026-12-21T00:00:00Z"
    expired = location_updates_for_change(
        PatchLocationRequest.model_validate(
            {"change": "storage-status", "status": "restore_expired"}
        )
    )
    assert expired["restore_expiry"] is None
    plain = location_updates_for_change(
        PatchLocationRequest.model_validate({"change": "storage-status", "status": "available"})
    )
    assert "restore_expiry" not in plain
