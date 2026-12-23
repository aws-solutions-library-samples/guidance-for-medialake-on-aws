"""Tests for POST /pipelines/executions/{id}/abort (the resume tests live in
``test_resume_execution_route.py``).

The repository and SFN client are replaced with MagicMocks so no real AWS calls
are made; the suite's conftest stubs the pipeline authorization lookup.

Abort = native SFN StopExecution on a running execution.
"""

from __future__ import annotations

import json
import time
from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import Execution, ExecutionStatus

from shared_utilities import register_exception_handlers

TENANT_ID = "tenant-abc"
USER_ID = "user-xyz"
EXEC_ID = "exec-1234"
EXEC_ARN = "arn:aws:states:us-east-1:123456789012:execution:mlake-dev-pipeline-x:exec-1234"


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID


def _iso_ago(seconds: float) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(time.time() - seconds, tz=UTC).isoformat()


def _make_execution(
    status: ExecutionStatus, *, arn: str = EXEC_ARN, age_s: float = 60.0
) -> Execution:
    return Execution(
        execution_id=EXEC_ID,
        tenant_id=TENANT_ID,
        pipeline_id="pipe-1",
        pipeline_name="my-pipeline",
        status=status,
        execution_arn=arn,
        start_time=_iso_ago(age_s),
    )


def _make_event(path: str) -> dict:
    parts = path.strip("/").split("/")
    exec_id = parts[2] if len(parts) >= 3 else None
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
        "pathParameters": {"executionId": exec_id},
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "POST",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _resolve(resolver: APIGatewayRestResolver, event: dict) -> dict:
    with patch("shared_utilities.get_current_context", return_value=_MockCtx()):
        response = resolver.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


@pytest.fixture()
def abort_resolver(monkeypatch):
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", "test-executions")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    import pipelines.api.routes.abort_execution as mod

    mod._exec_repository = None
    mod._sfn_client = None

    r = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(r)
    from pipelines.api.routes.abort_execution import register_abort_execution_route

    register_abort_execution_route(r)
    yield r
    mod._exec_repository = None
    mod._sfn_client = None


# ---------------------------------------------------------------------------
# Abort
# ---------------------------------------------------------------------------


class TestAbortExecution:
    def test_abort_running_calls_stop(self, abort_resolver):
        import pipelines.api.routes.abort_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.RUNNING)
        mod._exec_repository = repo
        sfn = MagicMock()
        mod._sfn_client = sfn

        with patch("pipelines.api.routes.abort_execution.publish_detail"):
            result = _resolve(abort_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/abort"))

        assert result["statusCode"] == 202
        assert result["body"]["data"]["status"] == "aborting"
        sfn.stop_execution.assert_called_once()
        assert sfn.stop_execution.call_args.kwargs["executionArn"] == EXEC_ARN

    def test_abort_terminal_is_rejected(self, abort_resolver):
        import pipelines.api.routes.abort_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.SUCCEEDED)
        mod._exec_repository = repo
        sfn = MagicMock()
        mod._sfn_client = sfn

        result = _resolve(abort_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/abort"))

        assert result["statusCode"] == 400
        sfn.stop_execution.assert_not_called()

    def test_abort_missing_execution_is_404(self, abort_resolver):
        import pipelines.api.routes.abort_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = None
        mod._exec_repository = repo
        mod._sfn_client = MagicMock()

        result = _resolve(abort_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/abort"))
        assert result["statusCode"] == 404
