"""PUT/DELETE /assets/{id}/thumbnail-crop — thumbnail art direction.

Locks in:
1. Setting a crop stores the rect, publishes AssetThumbnailCropChanged with
   the crop-revision key segment, and requires the assets:edit scope.
2. crop_revision parity with the node handler's cropRevision (A-6): the
   hardcoded vector was verified against BOTH implementations
   (sha256("10:20:300:400")[:8] == "52bdb743").
3. Clearing removes the attribute (None-valued update = REMOVE) and is
   idempotent — clearing an uncropped asset emits nothing.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

# Verified against the image-proxy node's cropRevision.
RECT = {"x": 10, "y": 20, "width": 300, "height": 400}
RECT_REVISION = "52bdb743"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(method: str, asset_id: str, body: dict | None) -> dict:
    return {
        "httpMethod": method,
        "path": f"/assets/{asset_id}/thumbnail-crop",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"asset_id": asset_id},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx(has_edit: bool = True) -> MagicMock:
    ctx = MagicMock(tenant_id="tenant-1", user_id="user-123")
    ctx.has_permission.side_effect = lambda scope: has_edit and scope == "assets:edit"
    return ctx


class TestCropRevision:
    """Pure domain parity (the node addresses output keys with this)."""

    def test_vector_matches_node_implementation(self):
        from domain.thumbnail_crop import ThumbnailCropRect, crop_revision

        assert crop_revision(ThumbnailCropRect(**RECT)) == RECT_REVISION

    def test_none_is_auto(self):
        from domain.thumbnail_crop import AUTO_REVISION, crop_revision

        assert crop_revision(None) == AUTO_REVISION == "auto"


class TestSetThumbnailCrop:
    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_stores_rect_and_emits_with_revision(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_meta_core.return_value = {"asset_id": "ast-1", "status": "active"}

        resp = handler(_event("PUT", "ast-1", RECT), lambda_context)
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["cropRevision"] == RECT_REVISION
        assert data["thumbnailCrop"] == RECT

        updates = mock_repo.update_meta_core.call_args.args[2]
        assert updates["thumbnail_crop"] == RECT

        event = mock_publish.call_args.args[0]
        assert type(event).__name__ == "AssetThumbnailCropChanged"
        assert event.crop_revision == RECT_REVISION
        assert event.thumbnail_crop == RECT

    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_requires_assets_edit_scope(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx(has_edit=False)

        resp = handler(_event("PUT", "ast-1", RECT), lambda_context)
        assert resp["statusCode"] == 403
        mock_repo.update_meta_core.assert_not_called()
        mock_publish.assert_not_called()

    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_invalid_rect_is_400(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        resp = handler(
            _event("PUT", "ast-1", {"x": 0, "y": 0, "width": 0, "height": 10}), lambda_context
        )
        assert resp["statusCode"] == 400
        mock_repo.update_meta_core.assert_not_called()

    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_missing_asset_is_404(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_meta_core.return_value = None

        resp = handler(_event("PUT", "ast-x", RECT), lambda_context)
        assert resp["statusCode"] == 404


class TestClearThumbnailCrop:
    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_clears_via_remove_and_emits_auto(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_meta_core.return_value = {"asset_id": "ast-1", "thumbnail_crop": RECT}

        resp = handler(_event("DELETE", "ast-1", None), lambda_context)
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["thumbnailCrop"] is None
        assert data["cropRevision"] == "auto"

        # None-valued update = REMOVE in the repository's generic update.
        updates = mock_repo.update_meta_core.call_args.args[2]
        assert updates["thumbnail_crop"] is None

        event = mock_publish.call_args.args[0]
        assert event.thumbnail_crop is None
        assert event.crop_revision == "auto"

    @patch("api.routes.manage_thumbnail_crop.publish_event")
    @patch("api.routes.manage_thumbnail_crop._repository")
    @patch("api.routes.manage_thumbnail_crop.get_current_context")
    def test_clearing_uncropped_asset_is_idempotent(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_meta_core.return_value = {"asset_id": "ast-1"}

        resp = handler(_event("DELETE", "ast-1", None), lambda_context)
        assert resp["statusCode"] == 200
        mock_repo.update_meta_core.assert_not_called()
        mock_publish.assert_not_called()
