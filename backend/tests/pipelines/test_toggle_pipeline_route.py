"""Tests for POST /pipelines/{pipelineId}/disable and /enable routes.

Tests are in-tree (alongside the route module) and mirror the lightweight
pattern used in ``infra/test_event_source_toggle.py``: no moto, no real AWS,
all external calls replaced with unittest.mock objects.

The resolver is built fresh for each test via a fixture so lazy singletons
are reset between tests.

Response envelope shape (from shared_utilities.json_response / error_response):
- Success:  {"data": {...camelCase keys...}, "meta": {...}}
- Error:    {"error": {"code": ..., "message": ...}, ...}

Keys are snake_case in the implementation but auto-converted to camelCase at
the API boundary, e.g. ``pipeline_id`` → ``pipelineId``.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import DeploymentStatus, Pipeline, PipelineConfiguration
from infra.event_source_toggle import ToggleResult, ToggleStatus

from shared_utilities import register_exception_handlers

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TENANT_ID = "tenant-abc"
USER_ID = "user-xyz"
PIPELINE_ID = "abcdef01-1234-5678-9012-abcdefabcdef"  # first 8 chars: "abcdef01"
ESM_UUID = "esm-uuid-1234"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID


def _make_pipeline(active: bool = True) -> Pipeline:
    """Return a minimal valid Pipeline domain object."""
    return Pipeline(
        pipeline_id=PIPELINE_ID,
        tenant_id=TENANT_ID,
        name="my-pipeline",
        description="test",
        active=active,
        status=DeploymentStatus.DEPLOYED,
        configuration=PipelineConfiguration(),
        version_token="old-token",
    )


def _make_event(method: str, path: str) -> dict:
    """Build a minimal API Gateway proxy event."""
    parts = path.strip("/").split("/")
    # Extract pipelineId from e.g. /pipelines/<id>/disable
    pipeline_id = parts[1] if len(parts) >= 2 else None
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": {"pipelineId": pipeline_id} if pipeline_id else None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _resolve(resolver: APIGatewayRestResolver, event: dict) -> dict:
    """Invoke the resolver with a mocked context and return a parsed response dict."""
    with patch("shared_utilities.get_current_context", return_value=_MockCtx()):
        response = resolver.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ---------------------------------------------------------------------------
# Fixture — fresh resolver + mocked singletons for each test
# ---------------------------------------------------------------------------


@pytest.fixture()
def resolver(monkeypatch):
    """Build a fresh APIGatewayRestResolver with toggle routes registered.

    The PIPELINES_TABLE_NAME env var is set to a sentinel; the repository is
    replaced by a MagicMock so no real DynamoDB calls are made. The Lambda
    client singleton is similarly replaced.
    """
    monkeypatch.setenv("PIPELINES_TABLE_NAME", "test-pipelines")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TestPipelines")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    import pipelines.api.routes.toggle_pipeline as mod

    # Reset lazy singletons so each test starts clean
    mod._repository = None
    mod._lambda_client = None

    r = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(r)

    from pipelines.api.routes.toggle_pipeline import register_toggle_pipeline_routes

    register_toggle_pipeline_routes(r)

    yield r

    # Cleanup singletons after test
    import pipelines.api.routes.toggle_pipeline as _mod

    _mod._repository = None
    _mod._lambda_client = None


# ---------------------------------------------------------------------------
# Tests — disable
# ---------------------------------------------------------------------------


class TestDisablePipeline:
    def test_disable_enabled_esm(self, resolver):
        """POST /pipelines/{id}/disable calls ESM toggle with enabled=False,
        persists active=False on the pipeline, and returns 200 with esmStatus=updated.

        Response envelope: {"data": {"pipelineId": ..., "active": ...,
                            "trigger": {"esmStatus": ..., "esmUuid": ...}}}
        """
        pipeline = _make_pipeline(active=True)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline
        mock_repo.update.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.UPDATED, uuid=ESM_UUID)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ) as mock_toggle:
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/disable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["pipelineId"] == PIPELINE_ID
        assert data["active"] is False
        assert data["trigger"]["esmStatus"] == "updated"
        assert data["trigger"]["esmUuid"] == ESM_UUID

        # ESM toggle called with enabled=False
        mock_toggle.assert_called_once()
        call_kwargs = mock_toggle.call_args[1]
        assert call_kwargs["enabled"] is False

        # Repository update was called; verify active was set to False
        mock_repo.update.assert_called_once()
        updated_pipeline = mock_repo.update.call_args[0][1]
        assert updated_pipeline.active is False

    def test_disable_noop(self, resolver):
        """ESM already disabled → NO_OP status; pipeline flag still persisted."""
        pipeline = _make_pipeline(active=False)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline
        mock_repo.update.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.NO_OP, uuid=ESM_UUID)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ):
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/disable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["active"] is False
        assert result["body"]["data"]["trigger"]["esmStatus"] == "no_op"
        mock_repo.update.assert_called_once()

    def test_disable_returns_409_when_pending(self, resolver):
        """ESM mid-transition → 409 PIPE_TRIGGER_PENDING; repository.update NOT called."""
        pipeline = _make_pipeline(active=True)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.PENDING, uuid=ESM_UUID)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ):
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/disable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 409
        # error_response wraps under "error" key
        assert result["body"]["error"]["code"] == "PIPE_TRIGGER_PENDING"
        # Repository update must NOT be called on PENDING
        mock_repo.update.assert_not_called()

    def test_disable_not_found_esm(self, resolver):
        """No ESM found (DRAFT pipeline) → 200; active flag still persisted."""
        pipeline = _make_pipeline(active=True)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline
        mock_repo.update.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.NOT_FOUND, uuid=None)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ):
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/disable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["active"] is False
        assert data["trigger"]["esmStatus"] == "not_found"
        assert data["trigger"]["esmUuid"] is None
        mock_repo.update.assert_called_once()

    def test_disable_missing_pipeline(self, resolver):
        """Pipeline not in DynamoDB → 404."""
        mock_repo = MagicMock()
        mock_repo.get.return_value = None

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch("pipelines.api.routes.toggle_pipeline.set_event_source_enabled") as mock_toggle:
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/disable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 404
        mock_toggle.assert_not_called()
        mock_repo.update.assert_not_called()


# ---------------------------------------------------------------------------
# Tests — enable
# ---------------------------------------------------------------------------


class TestEnablePipeline:
    def test_enable_disabled_esm(self, resolver):
        """POST /pipelines/{id}/enable calls ESM toggle with enabled=True,
        persists active=True on the pipeline, and returns 200 with esmStatus=updated.
        """
        pipeline = _make_pipeline(active=False)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline
        mock_repo.update.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.UPDATED, uuid=ESM_UUID)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ) as mock_toggle:
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/enable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["pipelineId"] == PIPELINE_ID
        assert data["active"] is True
        assert data["trigger"]["esmStatus"] == "updated"
        assert data["trigger"]["esmUuid"] == ESM_UUID

        # ESM toggle called with enabled=True
        mock_toggle.assert_called_once()
        call_kwargs = mock_toggle.call_args[1]
        assert call_kwargs["enabled"] is True

        # Repository update was called; verify active was set to True
        mock_repo.update.assert_called_once()
        updated_pipeline = mock_repo.update.call_args[0][1]
        assert updated_pipeline.active is True

    def test_enable_returns_409_when_pending(self, resolver):
        """ESM mid-transition → 409 PIPE_TRIGGER_PENDING; repository.update NOT called."""
        pipeline = _make_pipeline(active=False)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.PENDING, uuid=ESM_UUID)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ):
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/enable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "PIPE_TRIGGER_PENDING"
        mock_repo.update.assert_not_called()

    def test_enable_not_found_esm(self, resolver):
        """No ESM found → 200; active flag still persisted (intent recorded)."""
        pipeline = _make_pipeline(active=False)

        mock_repo = MagicMock()
        mock_repo.get.return_value = pipeline
        mock_repo.update.return_value = pipeline

        toggle_result = ToggleResult(status=ToggleStatus.NOT_FOUND, uuid=None)

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch(
            "pipelines.api.routes.toggle_pipeline.set_event_source_enabled",
            return_value=toggle_result,
        ):
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/enable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["active"] is True
        assert result["body"]["data"]["trigger"]["esmStatus"] == "not_found"
        mock_repo.update.assert_called_once()

    def test_enable_missing_pipeline(self, resolver):
        """Pipeline not in DynamoDB → 404."""
        mock_repo = MagicMock()
        mock_repo.get.return_value = None

        import pipelines.api.routes.toggle_pipeline as mod

        mod._repository = mock_repo

        with patch("pipelines.api.routes.toggle_pipeline.set_event_source_enabled") as mock_toggle:
            event = _make_event("POST", f"/pipelines/{PIPELINE_ID}/enable")
            result = _resolve(resolver, event)

        assert result["statusCode"] == 404
        mock_toggle.assert_not_called()
        mock_repo.update.assert_not_called()
