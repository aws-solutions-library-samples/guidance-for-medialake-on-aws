"""Unit tests for GET /assets/by-checksum route (four-axis GSI1 HASH# lookup)."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _make_apigw_event(method: str, path: str, query_params: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


class TestLookupByChecksum:
    """GET /assets/by-checksum returns the {assetId, representationId, componentId} tuple."""

    @patch("api.routes.lookup_by_checksum._repository")
    @patch("api.routes.lookup_by_checksum.get_current_context")
    def test_returns_200_when_asset_found(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        # find_components_by_hash returns raw Component rows (GSI1 HASH#).
        mock_repo.find_components_by_hash.return_value = [
            {
                "PK": "TENANT#tenant-1#ASSET#ast-001",
                "SK": "REP#rep-1#COMP#comp-1",
                "representation_id": "rep-1",
                "component_id": "comp-1",
                "content_hash": "abc123",
            }
        ]

        event = _make_apigw_event(
            "GET", "/assets/by-checksum", query_params={"algorithm": "CRC64NVME", "value": "abc123"}
        )
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data == {"assetId": "ast-001", "representationId": "rep-1", "componentId": "comp-1"}
        mock_repo.find_components_by_hash.assert_called_once_with("tenant-1", "CRC64NVME", "abc123")

    @patch("api.routes.lookup_by_checksum._repository")
    @patch("api.routes.lookup_by_checksum.get_current_context")
    def test_returns_404_when_no_match(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_components_by_hash.return_value = []

        event = _make_apigw_event(
            "GET", "/assets/by-checksum", query_params={"algorithm": "CRC64NVME", "value": "nope"}
        )
        response = handler(event, lambda_context)
        assert response["statusCode"] == 404

    @patch("api.routes.lookup_by_checksum._repository")
    @patch("api.routes.lookup_by_checksum.get_current_context")
    def test_returns_400_missing_params(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        assert (
            handler(_make_apigw_event("GET", "/assets/by-checksum", {}), lambda_context)[
                "statusCode"
            ]
            == 400
        )
        assert (
            handler(
                _make_apigw_event("GET", "/assets/by-checksum", {"algorithm": "CRC64NVME"}),
                lambda_context,
            )["statusCode"]
            == 400
        )
