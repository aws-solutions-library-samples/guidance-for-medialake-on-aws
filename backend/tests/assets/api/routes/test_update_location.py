"""PATCH /assets/{id}/locations/{locId} — per-Location storage state."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _patch_event(asset_id: str, location_id: str, body: dict) -> dict:
    return {
        "httpMethod": "PATCH",
        "path": f"/assets/{asset_id}/locations/{location_id}",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"asset_id": asset_id, "location_id": location_id},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


class TestPatchLocation:
    """The pinned per-Location storage-state endpoint with a `change` discriminator."""

    @patch("api.routes.update_location.publish_event")
    @patch("api.routes.update_location._repository")
    @patch("api.routes.update_location.get_current_context")
    def test_storage_class_change_rolls_up_and_emits(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_location_in_asset.return_value = {
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
        }
        mock_repo.list_locations.return_value = [
            {
                "representation_id": "rep-1",
                "storage_class": "GLACIER",
                "storage_status": "available",
            }
        ]

        resp = handler(
            _patch_event("ast-1", "loc-1", {"change": "storage-class", "storageClass": "GLACIER"}),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["locationId"] == "loc-1"
        assert data["assetEffectiveStorageClass"] == "GLACIER"
        mock_repo.update_location.assert_called_once()

    @patch("api.routes.update_location.publish_event")
    @patch("api.routes.update_location._repository")
    @patch("api.routes.update_location.get_current_context")
    def test_mark_deleted_emits_delete_marker_event(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_location_in_asset.return_value = {
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
        }
        mock_repo.list_locations.return_value = [
            {"representation_id": "rep-1", "storage_class": "STANDARD", "storage_status": "deleted"}
        ]

        resp = handler(_patch_event("ast-1", "loc-1", {"change": "mark-deleted"}), lambda_context)
        assert resp["statusCode"] == 200
        # mark-deleted emits BOTH EffectiveStorageClassChanged and AssetFileDeleteMarkerCreated
        emitted = {type(c.args[0]).__name__ for c in mock_publish.call_args_list}
        assert "AssetFileDeleteMarkerCreated" in emitted

    @patch("api.routes.update_location.publish_event")
    @patch("api.routes.update_location._repository")
    @patch("api.routes.update_location.get_current_context")
    def test_missing_location_is_404(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_location_in_asset.return_value = None
        resp = handler(
            _patch_event(
                "ast-1", "missing", {"change": "storage-class", "storageClass": "GLACIER"}
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 404

    @patch("api.routes.update_location.publish_event")
    @patch("api.routes.update_location._repository")
    @patch("api.routes.update_location.get_current_context")
    def test_last_source_original_removal_tombstones_asset(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """Removing the last source_original Location tombstones the Asset
        (AssetMovedToTrash), driven from the per-Location PATCH."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_location_in_asset.return_value = {
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
        }
        # Post-change tree: the only source_original Location is now deleted.
        mock_repo.list_representations.return_value = [
            {"representation_id": "rep-1", "purposes": ["source/original"]}
        ]
        mock_repo.list_locations.return_value = [
            {"representation_id": "rep-1", "storage_class": "STANDARD", "storage_status": "deleted"}
        ]
        mock_repo.find_meta_core.return_value = {"status": "active", "rev": 2}
        mock_repo.apply_lifecycle.side_effect = lambda _t, _a, **kw: {
            **kw["updates"],
            "rev": kw["expected_rev"] + 1,
        }

        resp = handler(_patch_event("ast-1", "loc-1", {"change": "mark-deleted"}), lambda_context)
        assert resp["statusCode"] == 200
        emitted = {type(c.args[0]).__name__ for c in mock_publish.call_args_list}
        assert "AssetMovedToTrash" in emitted
        # A byte-removal tombstone is purge-eligible (purge_at set).
        core_updates = mock_repo.apply_lifecycle.call_args.kwargs["updates"]
        assert core_updates["status"] == "trashed"
        assert core_updates["lifecycle"]["cause"] == "source_deleted"
        assert core_updates["purge_at"] is not None

    @patch("api.routes.update_location.publish_event")
    @patch("api.routes.update_location._repository")
    @patch("api.routes.update_location.get_current_context")
    def test_out_of_order_sequencer_is_skipped(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """A storage event with an older sequencer than the last applied is a no-op."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_location_in_asset.return_value = {
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "last_sequencer": "00FF",
        }

        resp = handler(
            _patch_event("ast-1", "loc-1", {"change": "mark-deleted", "sequencer": "0055"}),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"]["skipped"] == "out_of_order_sequencer"
        mock_repo.update_location.assert_not_called()
