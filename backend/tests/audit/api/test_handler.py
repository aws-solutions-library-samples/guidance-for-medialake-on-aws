"""Unit tests for the Activity API handler (routes + scope wiring)."""

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.api.handler  # noqa: F401
from audit.domain.exceptions import FgacDenialError

_SAMPLE_DOC = {
    "event_id": "evt-1",
    "tenant_id": "tenant-1",
    "source": "media-lake.users",
    "detail_type": "UserCreated",
    "actor_id": "user:u-1",
    "actor_label": "Ann Smith",
    "action_type": "created",
    "resource_type": "user",
    "severity": "info",
    "detail": {"foo": "bar"},
    "timestamp": "2026-01-01T00:00:00Z",
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "audit")
    monkeypatch.setenv("ACTIVITY_EXPORT_FUNCTION_NAME", "test-export-fn")
    monkeypatch.setenv("ACTIVITY_EXPORTS_BUCKET", "test-bucket")


def _ctx(*, platform: bool = False) -> MagicMock:
    ctx = MagicMock(tenant_id="tenant-1", user_id="user-123")
    ctx.has_permission.side_effect = lambda perm: platform and perm.startswith("platform.activity:")
    return ctx


def _make_apigw_event(
    method: str, path: str, query_params: dict | None = None, body: dict | None = None
) -> dict:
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
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


class TestListRoute:
    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_get_activity_returns_paginated_results(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.search_activity_events.return_value = {
            "items": [_SAMPLE_DOC],
            "next_cursor": None,
        }

        response = handler(_make_apigw_event("GET", "/activity"), lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["data"]["items"][0]["eventId"] == "evt-1"

    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_filters_flow_through_camel_or_snake(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.search_activity_events.return_value = {"items": [], "next_cursor": None}

        handler(
            _make_apigw_event(
                "GET",
                "/activity",
                {
                    "actorId": "user:u-1",
                    "actionType": "deleted",
                    "resourceType": "team",
                    "severity": "warning",
                    "includeAuthDecisions": "true",
                    "q": "ann",
                },
            ),
            lambda_context,
        )
        query = mock_search.search_activity_events.call_args[0][0]
        assert query.actor_id == "user:u-1"
        assert query.action_type == "deleted"
        assert query.resource_type == "team"
        assert query.severity == "warning"
        assert query.include_auth_decisions is True
        assert query.q == "ann"
        assert query.tenant_id == "tenant-1"

    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_auth_decisions_are_excluded_unless_asked(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.search_activity_events.return_value = {"items": [], "next_cursor": None}

        handler(_make_apigw_event("GET", "/activity"), lambda_context)
        assert mock_search.search_activity_events.call_args[0][0].include_auth_decisions is False

    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_tenant_admin_platform_flag_is_ignored(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx(platform=False)
        mock_search.search_activity_events.return_value = {"items": [], "next_cursor": None}

        handler(
            _make_apigw_event(
                "GET", "/activity", {"platformScope": "true", "tenantId": "tenant-2"}
            ),
            lambda_context,
        )
        query = mock_search.search_activity_events.call_args[0][0]
        assert query.tenant_id == "tenant-1"
        assert query.platform_scope is False

    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_platform_admin_can_go_cross_tenant(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx(platform=True)
        mock_search.search_activity_events.return_value = {"items": [], "next_cursor": None}

        handler(_make_apigw_event("GET", "/activity", {"platformScope": "true"}), lambda_context)
        query = mock_search.search_activity_events.call_args[0][0]
        assert query.tenant_id is None
        assert query.platform_scope is True

    @patch("scope.publish_event")
    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_fgac_denial_returns_403_not_404(
        self, mock_ctx, mock_search, mock_publish, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.search_activity_events.side_effect = FgacDenialError("403")

        response = handler(_make_apigw_event("GET", "/activity"), lambda_context)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body["error"]["code"] == "FORBIDDEN"
        assert body["error"]["message"] == "You are not authorized to perform this operation."
        assert "meta" in body
        mock_publish.assert_called_once()

    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_malformed_cursor_is_a_400(self, mock_ctx, mock_search, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.search_activity_events.side_effect = ValueError("malformed pagination cursor")

        response = handler(
            _make_apigw_event("GET", "/activity", {"cursor": "garbage"}), lambda_context
        )
        assert response["statusCode"] == 400


class TestFacetsRoute:
    @patch("audit.api.routes.list_events.search_gateway")
    @patch("scope.get_current_context")
    def test_facets_route_is_not_swallowed_by_the_id_route(
        self, mock_ctx, mock_search, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.facet_activity_events.return_value = {"severity": []}

        response = handler(_make_apigw_event("GET", "/activity/facets"), lambda_context)
        assert response["statusCode"] == 200
        assert "facets" in json.loads(response["body"])["data"]
        mock_search.facet_activity_events.assert_called_once()


class TestGetRoute:
    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.search_gateway")
    @patch("scope.get_current_context")
    def test_index_hit_needs_no_dynamo_read(self, mock_ctx, mock_search, mock_repo, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.get_activity_event.return_value = _SAMPLE_DOC

        event = _make_apigw_event("GET", "/activity/evt-1")
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        mock_repo.get_audit_record.assert_not_called()

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.search_gateway")
    @patch("scope.get_current_context")
    def test_index_miss_falls_back_to_dynamo(
        self, mock_ctx, mock_search, mock_repo, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_search.get_activity_event.return_value = None
        mock_repo.get_audit_record.return_value = _SAMPLE_DOC

        event = _make_apigw_event("GET", "/activity/evt-1")
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        mock_repo.get_audit_record.assert_called_once_with("tenant-1", "evt-1")

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.search_gateway")
    @patch("scope.get_current_context")
    def test_platform_admin_can_open_a_system_partition_event(
        self, mock_ctx, mock_search, mock_repo, lambda_context
    ):
        # The list route shows SYSTEM-partition events to a platform admin; without
        # this the detail route could never open one (it read the caller's tenant).
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx(platform=True)
        mock_search.get_activity_event.return_value = None
        mock_repo.get_audit_record.return_value = _SAMPLE_DOC

        event = _make_apigw_event("GET", "/activity/evt-1", {"tenantId": "SYSTEM"})
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        mock_repo.get_audit_record.assert_called_once_with("SYSTEM", "evt-1")

    @patch("audit.api.routes.get_event.repositories")
    @patch("audit.api.routes.get_event.search_gateway")
    @patch("scope.get_current_context")
    def test_tenant_admin_cannot_name_another_tenant(
        self, mock_ctx, mock_search, mock_repo, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx(platform=False)
        mock_search.get_activity_event.return_value = None
        mock_repo.get_audit_record.return_value = None

        event = _make_apigw_event("GET", "/activity/evt-1", {"tenantId": "tenant-2"})
        event["pathParameters"] = {"event_id": "evt-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404
        # Locked to the caller's own tenant; the param is ignored, not honoured.
        mock_repo.get_audit_record.assert_called_once_with("tenant-1", "evt-1")


class TestExportRoutes:
    @patch("audit.api.routes.export._lambda_client")
    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    @patch("scope.get_current_context")
    def test_post_export_creates_job_then_invokes_worker_async(
        self, mock_scope_ctx, mock_ctx, mock_repo, mock_lambda, lambda_context
    ):
        from audit.api.handler import handler

        mock_scope_ctx.return_value = _ctx()
        mock_ctx.return_value = _ctx()
        client = MagicMock()
        mock_lambda.return_value = client

        response = handler(
            _make_apigw_event(
                "POST", "/activity/export", body={"format": "ndjson", "severity": "warning"}
            ),
            lambda_context,
        )

        assert response["statusCode"] == 202
        job = mock_repo.put_export_job.call_args[0][1]
        assert job["status"] == "pending"
        assert job["format"] == "ndjson"
        assert job["query"]["severity"] == "warning"
        assert job["query"]["tenant_id"] == "tenant-1"
        invoke_kwargs = client.invoke.call_args[1]
        assert invoke_kwargs["InvocationType"] == "Event"
        assert invoke_kwargs["FunctionName"] == "test-export-fn"
        payload = json.loads(invoke_kwargs["Payload"])
        assert payload["job_id"] == job["job_id"]
        assert payload["format"] == "ndjson"

    @patch("audit.api.routes.export._s3_client")
    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    def test_get_complete_job_mints_a_fresh_download_url(
        self, mock_ctx, mock_repo, mock_s3, lambda_context
    ):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_export_job.return_value = {
            "job_id": "job-1",
            "status": "complete",
            "format": "csv",
            "requested_at": "2026-01-01T00:00:00Z",
            "requested_by": "user-123",
            "row_count": 42,
            "truncated": False,
            "s3_key": "activity-exports/tenant-1/job-1.csv",
        }
        mock_s3.return_value.generate_presigned_url.return_value = "https://signed.example/x"

        event = _make_apigw_event("GET", "/activity/export/job-1")
        event["pathParameters"] = {"job_id": "job-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])["data"]
        assert body["downloadUrl"] == "https://signed.example/x"
        assert body["rowCount"] == 42

    @patch("audit.api.routes.export._s3_client")
    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    def test_get_pending_job_has_no_url(self, mock_ctx, mock_repo, mock_s3, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_export_job.return_value = {
            "job_id": "job-1",
            "status": "pending",
            "format": "csv",
            "requested_at": datetime.now(UTC).isoformat(),
            "requested_by": "user-123",
        }

        event = _make_apigw_event("GET", "/activity/export/job-1")
        event["pathParameters"] = {"job_id": "job-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])["data"]
        assert body["status"] == "pending"
        assert body.get("downloadUrl") is None
        mock_s3.return_value.generate_presigned_url.assert_not_called()

    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    def test_unknown_job_is_404(self, mock_ctx, mock_repo, lambda_context):
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_export_job.return_value = None

        event = _make_apigw_event("GET", "/activity/export/nope")
        event["pathParameters"] = {"job_id": "nope"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404

    @patch("audit.api.routes.export._s3_client")
    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    def test_another_users_job_is_404_not_shared(
        self, mock_ctx, mock_repo, mock_s3, lambda_context
    ):
        """The job partition is the tenant, but the job belongs to its requester:
        a platform-scoped export file holds other tenants' data, so a tenant
        member must not be able to fetch a colleague's job by id. 404, not 403
        — the id's existence is not confirmed either."""
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_export_job.return_value = {
            "job_id": "job-1",
            "status": "complete",
            "format": "csv",
            "requested_at": datetime.now(UTC).isoformat(),
            "requested_by": "someone-else",
            "s3_key": "activity-exports/tenant-1/job-1.csv",
        }

        event = _make_apigw_event("GET", "/activity/export/job-1")
        event["pathParameters"] = {"job_id": "job-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404
        mock_s3.return_value.generate_presigned_url.assert_not_called()

    @patch("audit.api.routes.export._s3_client")
    @patch("audit.api.routes.export.repositories")
    @patch("audit.api.routes.export.get_current_context")
    def test_stale_running_job_reports_failed(self, mock_ctx, mock_repo, mock_s3, lambda_context):
        """A Lambda timeout/OOM escapes the worker's try/except and leaves the
        record 'running' forever; the read side downgrades it after an hour."""
        from audit.api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_export_job.return_value = {
            "job_id": "job-1",
            "status": "running",
            "format": "csv",
            "requested_at": "2026-01-01T00:00:00+00:00",
            "requested_by": "user-123",
        }

        event = _make_apigw_event("GET", "/activity/export/job-1")
        event["pathParameters"] = {"job_id": "job-1"}
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])["data"]
        assert body["status"] == "failed"
        assert body["error"]
        mock_s3.return_value.generate_presigned_url.assert_not_called()


def test_export_download_url_is_signed_with_sigv4(monkeypatch):
    """Export files sit in an SSE-KMS bucket, and S3 refuses a SigV2 presigned URL for
    an SSE-KMS object (400 "...require AWS Signature Version 4"). boto3 presigns with
    SigV2 unless told otherwise, which is what a live export download hit."""
    from audit.api.routes import export

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    url = export._s3_client().generate_presigned_url(
        "get_object", Params={"Bucket": "test-bucket", "Key": "k"}, ExpiresIn=60
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "Signature=" not in url.split("X-Amz-Signature=")[0]
