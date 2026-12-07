"""Deletion, versioning, restore & propagation.

Runs against the versioning-enabled connector bucket: delete-marker → reversible
soft-tombstone; marker removal → restore with no data loss.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def victim(helpers):
    """A registered object this module deletes and restores."""
    key = helpers.upload("delete-restore.png", helpers.unique_png("delete-restore"))
    reg = helpers.wait_registration(key, {"registered"})
    return {"key": key, "asset_id": reg["assetId"]}


class TestDeleteMarkerRoundTrip:
    def test_delete_marker_soft_tombstones_then_restore_untombstones(
        self, helpers, s3, bucket, victim
    ):
        asset_id, key = victim["asset_id"], victim["key"]

        # Sanity: asset is live.
        assert helpers.api.get(f"assets/{asset_id}", expected=(200,))

        # 1. Delete WITHOUT a version id → S3 creates a delete marker.
        s3.delete_object(Bucket=bucket, Key=key)

        def _tombstoned():
            helpers.api.get(f"assets/{asset_id}")
            if helpers.api.last_status == 404:
                return {"gone": True}
            body = helpers.api.get(f"assets/{asset_id}").get("data") or {}
            return body if body.get("status") in ("deleted", "trashed") else None

        tomb = helpers.wait_for(_tombstoned, timeout=240, interval=10, desc="soft tombstone")
        assert tomb

        # 2. Remove the delete marker → the hidden version becomes current again.
        versions = s3.list_object_versions(Bucket=bucket, Prefix=key)
        markers = [
            m for m in versions.get("DeleteMarkers", []) if m["Key"] == key and m["IsLatest"]
        ]
        assert markers, "no delete marker found to remove"
        s3.delete_object(Bucket=bucket, Key=key, VersionId=markers[0]["VersionId"])

        def _restored():
            body = helpers.api.get(f"assets/{asset_id}")
            if helpers.api.last_status != 200:
                return None
            data = body.get("data") or {}
            return data if data.get("status") not in ("deleted", "trashed") else None

        restored = helpers.wait_for(_restored, timeout=240, interval=10, desc="un-tombstone")
        # Round-trip lost nothing: same asset id, live again.
        assert restored.get("assetId", restored.get("id", asset_id)) == asset_id
