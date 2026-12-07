"""Route tests for PUT /entities/{id}/primary-asset (entity cards).

The human override of the automatic primary-asset lifecycle: 404 on a missing
or deleted entity, 400 when the asset is not one of the entity's own links,
and on success a persisted ``primary_asset_id`` + an ``EntityUpdated`` emission
(so the entities-0001 doc re-indexes with the new pointer).

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

from tests._support.activity import committing


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _asset_link(asset_id: str, created_at: str = "2026-01-01T00:00:00+00:00") -> dict:
    return {
        "relationship_id": f"rel-{asset_id}",
        "relationship_type": "depicts",
        "source_id": asset_id,
        "source_type": "asset",
        "target_id": "e-1",
        "target_type": "person",
        "created_at": created_at,
    }


def _entity(primary: str | None = None) -> dict:
    item = {
        "entity_id": "e-1",
        "entity_type_id": "person",
        "name": "Ada",
        "status": "active",
        "asset_count": 2,
    }
    if primary:
        item["primary_asset_id"] = primary
    return item


class TestSetPrimaryAsset:
    @patch("routes.primary_asset.resolve_entity_art")
    @patch("routes.primary_asset.publish_event", create=True)
    @patch("routes.primary_asset._repository")
    @patch("routes.primary_asset.get_current_context")
    def test_put_sets_primary_and_emits_entity_updated(
        self, mock_ctx, mock_repo, mock_publish, mock_art, lambda_context
    ):
        from api.handler import handler
        from routes.thumbnail_resolution import EntityArt

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_relationships.return_value = [_asset_link("a-1"), _asset_link("a-2")]
        mock_repo.update.side_effect = committing(
            mock_publish, lambda *_a, **_k: {**_entity(), "primary_asset_id": "a-2"}
        )
        mock_art.return_value = {
            "e-1": EntityArt(
                thumbnail="/media/thumb/t/a-2/320.webp", asset_type="video", asset_id="a-2"
            )
        }

        response = handler(
            _event("PUT", "/entities/e-1/primary-asset", body={"assetId": "a-2"}),
            lambda_context,
        )

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["primaryAssetId"] == "a-2"
        assert data["thumbnail"] == "/media/thumb/t/a-2/320.webp"
        # The art's type rides the response, so the card knows this is playable.
        assert data["thumbnailAssetType"] == "video"

        # Persisted through the ordinary update, as a primary-asset Activity.
        args, kwargs = mock_repo.update.call_args
        assert args[2] == {"primary_asset_id": "a-2"}
        assert kwargs["ctx"].actor_id == "user-1"
        assert kwargs["kind"] == "entity.primary_asset_changed"

        # EntityUpdated re-indexes the search doc with the new pointer.
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "EntityUpdated"
        assert event.entity_id == "e-1"

    @patch("routes.primary_asset.publish_event", create=True)
    @patch("routes.primary_asset._repository")
    @patch("routes.primary_asset.get_current_context")
    def test_put_400_when_asset_not_linked(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity()
        mock_repo.list_relationships.return_value = [_asset_link("a-1")]

        response = handler(
            _event("PUT", "/entities/e-1/primary-asset", body={"assetId": "a-unlinked"}),
            lambda_context,
        )

        assert response["statusCode"] == 400
        mock_repo.update.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.primary_asset.publish_event", create=True)
    @patch("routes.primary_asset._repository")
    @patch("routes.primary_asset.get_current_context")
    def test_put_404_when_entity_missing_or_deleted(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")

        mock_repo.get.return_value = None
        response = handler(
            _event("PUT", "/entities/missing/primary-asset", body={"assetId": "a-1"}),
            lambda_context,
        )
        assert response["statusCode"] == 404

        mock_repo.get.return_value = {**_entity(), "status": "deleted"}
        response = handler(
            _event("PUT", "/entities/e-1/primary-asset", body={"assetId": "a-1"}),
            lambda_context,
        )
        assert response["statusCode"] == 404
        mock_publish.assert_not_called()
