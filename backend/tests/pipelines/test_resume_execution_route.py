"""Tests for POST /pipelines/executions/{id}/resume.

In-tree, no moto: the repository and SFN client are replaced with MagicMocks so
no real AWS calls are made. Mirrors the pattern in ``test_toggle_pipeline.py``.

Resume = native SFN RedriveExecution on the SAME execution. A redrive restarts at the
state that failed last, so the route reads the run's history first and refuses a run
that ended in a Fail state (it would fail there again).
"""

from __future__ import annotations

import json
import time
from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from botocore.exceptions import ClientError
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
def resume_resolver(monkeypatch):
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", "test-executions")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    import pipelines.api.routes.resume_execution as mod

    mod._exec_repository = None
    mod._sfn_client = None

    r = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(r)
    from pipelines.api.routes.resume_execution import register_resume_execution_route

    register_resume_execution_route(r)
    yield r
    mod._exec_repository = None
    mod._sfn_client = None


# ---------------------------------------------------------------------------
# Resume
# ---------------------------------------------------------------------------


class TestResumeExecution:
    def test_resume_failed_within_window_calls_redrive(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED, age_s=60)
        mod._exec_repository = repo
        sfn = MagicMock()
        sfn.redrive_execution.return_value = {"redriveCount": 1}
        sfn.get_execution_history.return_value = {
            "events": [{"type": "ExecutionFailed"}, {"type": "TaskFailed"}]
        }
        mod._sfn_client = sfn

        with patch("pipelines.api.routes.resume_execution.publish_detail"):
            result = _resolve(
                resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume")
            )

        assert result["statusCode"] == 202
        assert result["body"]["data"]["mode"] == "resume"
        sfn.redrive_execution.assert_called_once_with(executionArn=EXEC_ARN)
        # The history is read newest first before the redrive.
        assert sfn.get_execution_history.call_args.kwargs["reverseOrder"] is True

    def test_resume_succeeded_is_rejected(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.SUCCEEDED)
        mod._exec_repository = repo
        sfn = MagicMock()
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 400  # not resume-eligible
        sfn.redrive_execution.assert_not_called()

    def test_resume_outside_window_is_rejected(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        # 15 days old — outside the 14-day SFN redrive window.
        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(
            ExecutionStatus.FAILED, age_s=15 * 24 * 3600
        )
        mod._exec_repository = repo
        sfn = MagicMock()
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 400
        sfn.redrive_execution.assert_not_called()

    def test_resume_of_a_run_that_ended_in_a_fail_state_is_refused(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED)
        mod._exec_repository = repo
        sfn = MagicMock()
        sfn.get_execution_history.return_value = {
            "events": [
                {"type": "ExecutionFailed"},
                {"type": "FailStateEntered", "stateEnteredEventDetails": {"name": "tx__failed"}},
                {"type": "ExecutionStarted"},
            ]
        }
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 409
        assert "tx__failed" in json.dumps(result["body"])
        assert "Re-run" in json.dumps(result["body"])
        sfn.redrive_execution.assert_not_called()

    def test_resume_without_an_execution_arn_is_refused(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED, arn="")
        mod._exec_repository = repo
        sfn = MagicMock()
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 400
        assert "no execution ARN" in json.dumps(result["body"])
        sfn.get_execution_history.assert_not_called()
        sfn.redrive_execution.assert_not_called()

    @pytest.mark.parametrize("code", ["ExecutionDoesNotExist", "StateMachineDoesNotExist"])
    def test_resume_when_step_functions_no_longer_holds_the_run_is_404(self, resume_resolver, code):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED)
        mod._exec_repository = repo
        sfn = MagicMock()
        sfn.get_execution_history.side_effect = ClientError(
            {"Error": {"Code": code, "Message": "gone"}}, "GetExecutionHistory"
        )
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 404
        assert "Re-run" in json.dumps(result["body"])
        sfn.redrive_execution.assert_not_called()

    def test_resume_refused_by_step_functions_is_409(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED)
        mod._exec_repository = repo
        sfn = MagicMock()
        sfn.get_execution_history.return_value = {"events": [{"type": "TaskFailed"}]}
        sfn.redrive_execution.side_effect = ClientError(
            {"Error": {"Code": "ExecutionNotRedrivable", "Message": "no"}}, "RedriveExecution"
        )
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        assert result["statusCode"] == 409
        assert "ExecutionNotRedrivable" in json.dumps(result["body"])

    def test_resume_throttled_by_step_functions_is_a_429_not_a_refusal(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = _make_execution(ExecutionStatus.FAILED)
        mod._exec_repository = repo
        sfn = MagicMock()
        sfn.get_execution_history.return_value = {"events": [{"type": "TaskFailed"}]}
        sfn.redrive_execution.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow"}}, "RedriveExecution"
        )
        mod._sfn_client = sfn

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))

        # Not a refusal: the shared handler answers a throttled call with 429, to retry.
        assert result["statusCode"] == 429

    def test_resume_missing_execution_is_404(self, resume_resolver):
        import pipelines.api.routes.resume_execution as mod

        repo = MagicMock()
        repo.get_execution.return_value = None
        mod._exec_repository = repo
        mod._sfn_client = MagicMock()

        result = _resolve(resume_resolver, _make_event(f"/pipelines/executions/{EXEC_ID}/resume"))
        assert result["statusCode"] == 404
