"""Unit tests for GET /assets/by-location route (four-axis GSI1 LOC# lookup)."""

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


class TestLookupByLocation:
    """GET /assets/by-location returns the {assetId, representationId, componentId, locationId} tuple."""

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_returns_200_when_asset_found(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        # find_by_location returns the raw Location row (GSI1 LOC#) with structural keys.
        mock_repo.find_by_location.return_value = {
            "PK": "TENANT#tenant-1#ASSET#ast-001",
            "SK": "REP#rep-1#COMP#comp-1#LOC#loc-1",
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "uri": "s3://my-bucket/path/video.mp4",
        }

        event = _make_apigw_event(
            "GET",
            "/assets/by-location",
            query_params={"rootId": "r-my-bucket", "key": "path/video.mp4"},
        )
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data == {
            "assetId": "ast-001",
            "representationId": "rep-1",
            "componentId": "comp-1",
            "locationId": "loc-1",
            "objectVersionId": None,
            "knownObjectVersionIds": [],
        }
        mock_repo.find_by_location.assert_called_once_with(
            "tenant-1", "s3", "s3://my-bucket/path/video.mp4"
        )

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_returns_404_when_not_found(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_by_location.return_value = None

        event = _make_apigw_event(
            "GET",
            "/assets/by-location",
            query_params={"rootId": "r-my-bucket", "key": "missing.mp4"},
        )
        response = handler(event, lambda_context)
        assert response["statusCode"] == 404

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_returns_400_missing_params(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        event = _make_apigw_event("GET", "/assets/by-location", query_params={})
        assert handler(event, lambda_context)["statusCode"] == 400

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_pending_review_pointer_returns_held_state_not_500(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """A quarantined duplicate-review candidate holds the uri: the route must
        surface the distinct pending state — the pointer's PK has no #ASSET# segment, and
        splitting it 502'd every sync/Explorer lookup of a pending object (test deployment)."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.find_by_location.return_value = {
            "PK": "TENANT#tenant-1#LOCPTR#s3#s3://my-bucket/dup.png",
            "SK": "LOCPTR",
            "entity_type": "review_pointer",
            "pending_review": True,
            "candidate_id": "drc-42",
        }

        event = _make_apigw_event(
            "GET", "/assets/by-location", query_params={"rootId": "r-my-bucket", "key": "dup.png"}
        )
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["pendingReview"] is True
        assert data["decision"] == "duplicate_review"
        assert data["assetId"] is None
        assert data["candidateId"] == "drc-42"


class TestLookupScope:
    """A lookup names a root and key the tenant may address; anything else is refused."""

    def _get(self, lambda_context, params):
        from api.handler import handler

        return handler(
            _make_apigw_event("GET", "/assets/by-location", query_params=params), lambda_context
        )

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_both_root_and_key_are_required(self, mock_ctx, mock_repo, lambda_context):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="u")
        for params in ({}, {"rootId": "r-b"}, {"key": "k"}, {"storageUri": "s3://b/k"}):
            assert self._get(lambda_context, params)["statusCode"] == 400
        mock_repo.find_by_location.assert_not_called()

    @patch("api.routes.lookup_by_location._roots")
    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_a_root_the_tenant_does_not_have_is_refused(
        self, mock_ctx, mock_repo, mock_roots, lambda_context
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="u")
        mock_roots.get.return_value = None
        response = self._get(lambda_context, {"rootId": "conn-x", "key": "a.mp4"})
        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "ROOT_NOT_FOUND"
        mock_repo.find_by_location.assert_not_called()

    @patch("api.routes.lookup_by_location._repository")
    @patch("api.routes.lookup_by_location.get_current_context")
    def test_another_tenants_managed_keys_are_refused(self, mock_ctx, mock_repo, lambda_context):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="u")
        response = self._get(
            lambda_context, {"rootId": "managed:derived", "key": "tenant/tenant-2/a/proxy.mp4"}
        )
        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "LOCATION_OUTSIDE_ROOT"
        mock_repo.find_by_location.assert_not_called()
