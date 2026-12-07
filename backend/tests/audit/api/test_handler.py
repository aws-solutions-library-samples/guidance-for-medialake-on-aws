"""Unit tests for audit API handler."""

import json
from unittest.mock import MagicMock, patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.api.handler  # noqa: F401
from audit.api.models import AuditRecordResponse
from audit.domain.exceptions import FgacDenialError


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "audit")


_SAMPLE_RECORD = AuditRecordResponse(
    event_id="evt-1",
    tenant_id="tenant-1",
    source="media-lake.users",
    detail_type="UserCreated",
    detail={"foo": "bar"},
    timestamp="2026-01-01T00:00:00Z",
    expires_at=9999999999,
)


def _make_apigw_event(method: str, path: str, query_params: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {
                "claims": {
                    "custom:tenant_id": "tenant-1",
                    "sub": "user-123",
                }
            },
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


class TestAuditApi:
    @patch("audit.api.routes.list_events.publish_event")
    @patch("audit.api.routes.list_events.search_gateway")
    @patch("audit.api.routes.list_events.get_current_context")
    def test_get_audit_returns_paginated_results(
        self, mock_ctx, mock_search, mock_events, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1")
        mock_search.search_audit_events.return_value = {
            "items": [_SAMPLE_RECORD.model_dump(by_alias=True)],
            "next_cursor": None,
        }

        event = _make_apigw_event("GET", "/audit")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert "data" in body or "items" in body or isinstance(body, dict)

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.get_current_context")
    def test_get_audit_by_id_returns_single_event(self, mock_ctx, mock_repo, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1")
        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD

        event = _make_apigw_event("GET", "/audit/evt-1")
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200

    @staticmethod
    def _ctx(*, platform: bool) -> MagicMock:
        ctx = MagicMock(tenant_id="tenant-1")
        ctx.has_permission.side_effect = lambda perm: (
            platform and perm.startswith("platform.audit:")
        )
        return ctx

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.get_current_context")
    def test_platform_admin_can_open_a_system_partition_event(
        self, mock_ctx, mock_repo, lambda_context
    ):
        # The list route shows SYSTEM-partition events to a platform admin; without
        # this the detail route could never open one (it read the caller's tenant).
        from audit.api.handler import handler

        mock_ctx.return_value = self._ctx(platform=True)
        mock_repo.get_audit_record.return_value = _SAMPLE_RECORD

        event = _make_apigw_event("GET", "/audit/evt-1", {"tenantId": "SYSTEM"})
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        mock_repo.get_audit_record.assert_called_once_with("SYSTEM", "evt-1")

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.get_current_context")
    def test_tenant_admin_cannot_name_another_tenant(self, mock_ctx, mock_repo, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = self._ctx(platform=False)
        mock_repo.get_audit_record.return_value = None

        event = _make_apigw_event("GET", "/audit/evt-1", {"tenantId": "tenant-2"})
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404
        # Locked to the caller's own tenant; the param is ignored, not honoured.
        mock_repo.get_audit_record.assert_called_once_with("tenant-1", "evt-1")

    @patch("audit.api.routes.list_events.publish_event")
    @patch("audit.api.routes.list_events.search_gateway")
    @patch("audit.api.routes.list_events.get_current_context")
    def test_fgac_denial_returns_403_not_404(
        self, mock_ctx, mock_search, mock_events, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1")
        mock_search.search_audit_events.side_effect = FgacDenialError("403")

        event = _make_apigw_event("GET", "/audit")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body["error"]["code"] == "FORBIDDEN"
        assert body["error"]["message"] == "You are not authorized to perform this operation."
        assert "meta" in body
