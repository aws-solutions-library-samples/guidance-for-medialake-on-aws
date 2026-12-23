"""Tests for the definition-choice on POST /pipelines/executions/{id}/retry.

Re-run starts a NEW execution. It targets the AS-RAN pinned version by default,
or the CURRENT pipeline definition when the caller opts in — falling back to
current when no version was pinned (pre-snapshot runs).

Start-path convergence: the route no longer calls
``sfn:StartExecution`` — it enqueues a ``PipelineTriggerRequested`` message
through the pipeline's trigger worker with the chosen definition pinned as
``state_machine_arn_override``. These tests assert on the enqueued event.
"""

from __future__ import annotations

import json
import time
from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import (
    DeploymentStatus,
    Execution,
    ExecutionStatus,
    Pipeline,
    PipelineConfiguration,
)

from shared_utilities import register_exception_handlers

TENANT_ID = "tenant-abc"
USER_ID = "user-xyz"
EXEC_ID = "exec-1234"
PIPELINE_ID = "abcdef01-1234-5678-9012-abcdefabcdef"
CURRENT_ARN = "arn:aws:states:us-east-1:123456789012:stateMachine:mlake-dev-pipeline-x"
VERSION_ARN = f"{CURRENT_ARN}:7"  # pinned as-ran version


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID


def _iso_ago(seconds: float) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(time.time() - seconds, tz=UTC).isoformat()


def _make_execution(*, version_arn: str = VERSION_ARN) -> Execution:
    return Execution(
        execution_id=EXEC_ID,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        pipeline_name="my-pipeline",
        status=ExecutionStatus.FAILED,
        execution_arn=f"arn:aws:states:us-east-1:123456789012:execution:mlake-dev-pipeline-x:{EXEC_ID}",
        sfn_version_arn=version_arn,
        start_time=_iso_ago(120),
        trigger_input={"foo": "bar"},
    )


def _make_pipeline() -> Pipeline:
    return Pipeline(
        pipeline_id=PIPELINE_ID,
        tenant_id=TENANT_ID,
        name="my-pipeline",
        description="test",
        active=True,
        status=DeploymentStatus.DEPLOYED,
        configuration=PipelineConfiguration(),
        version_token="tok",
        state_machine_arn=CURRENT_ARN,
        sqs_queue_arns={
            "mlake-dev-pipe-abcdef01-trigger": (
                "arn:aws:sqs:us-east-1:123456789012:mlake-dev-pipe-abcdef01-trigger"
            )
        },
    )


def _make_event(body: dict | None) -> dict:
    path = f"/pipelines/executions/{EXEC_ID}/retry"
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
        "pathParameters": {"executionId": EXEC_ID},
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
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
def resolver(monkeypatch):
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", "test-executions")
    monkeypatch.setenv("PIPELINES_TABLE_NAME", "test-pipelines")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    import pipelines.api.routes.retry_execution as mod

    mod._exec_repository = None
    mod._pipe_repository = None

    r = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(r)
    from pipelines.api.routes.retry_execution import register_retry_execution_route

    register_retry_execution_route(r)
    yield r
    mod._exec_repository = None
    mod._pipe_repository = None


def _wire(mod, *, version_arn: str = VERSION_ARN, execution: Execution | None = None):
    """Wire mocked repositories + a mocked SQS enqueue. Returns the SQS mock."""
    exec_repo = MagicMock()
    exec_repo.get_execution.return_value = execution or _make_execution(version_arn=version_arn)
    pipe_repo = MagicMock()
    pipe_repo.get.return_value = _make_pipeline()
    mod._exec_repository = exec_repo
    mod._pipe_repository = pipe_repo

    import infra.trigger_enqueue as te

    sqs = MagicMock()
    te._sqs_client = sqs
    return sqs


def _sent_event(sqs) -> dict:
    """Parse the enqueued PipelineTriggerRequested event body."""
    assert sqs.send_message.called, "expected an enqueue through the trigger worker"
    return json.loads(sqs.send_message.call_args.kwargs["MessageBody"])


@pytest.fixture(autouse=True)
def _permissive_grants(monkeypatch):
    """Stub the decision point permissive for these definition-choice tests."""
    import infra.authorization as authz

    monkeypatch.setattr(authz, "authorize", lambda *_a, **_k: None)
    monkeypatch.setattr(authz, "authorize_pipeline_id", lambda *_a, **_k: _make_pipeline())
    # The route module imported the symbol directly — patch that binding too.
    import pipelines.api.routes.retry_execution as mod

    monkeypatch.setattr(mod, "authorize_pipeline_id", lambda *_a, **_k: _make_pipeline())
    yield


@pytest.fixture(autouse=True)
def _reset_sqs_singleton():
    import infra.trigger_enqueue as te

    te._sqs_client = None
    yield
    te._sqs_client = None


class TestRetryDefinitionChoice:
    def test_default_targets_as_ran_version(self, resolver):
        """No body → default AS_RAN → enqueue pinned to the version ARN."""
        import pipelines.api.routes.retry_execution as mod

        sqs = _wire(mod)
        with patch("pipelines.api.routes.retry_execution.publish_detail"):
            result = _resolve(resolver, _make_event(None))

        assert result["statusCode"] == 202
        assert result["body"]["data"]["definitionChoice"] == "as_ran"
        event = _sent_event(sqs)
        assert event["detail"]["state_machine_arn_override"] == VERSION_ARN

    def test_current_choice_targets_current_arn(self, resolver):
        import pipelines.api.routes.retry_execution as mod

        sqs = _wire(mod)
        with patch("pipelines.api.routes.retry_execution.publish_detail"):
            result = _resolve(resolver, _make_event({"definition_choice": "current"}))

        assert result["statusCode"] == 202
        assert result["body"]["data"]["definitionChoice"] == "current"
        event = _sent_event(sqs)
        assert event["detail"]["state_machine_arn_override"] == CURRENT_ARN

    def test_as_ran_without_pinned_version_falls_back_to_current(self, resolver):
        import pipelines.api.routes.retry_execution as mod

        sqs = _wire(mod, version_arn="")  # pre-snapshot run
        with patch("pipelines.api.routes.retry_execution.publish_detail"):
            result = _resolve(resolver, _make_event({"definition_choice": "as_ran"}))

        assert result["statusCode"] == 202
        assert result["body"]["data"]["definitionChoice"] == "current"
        event = _sent_event(sqs)
        assert event["detail"]["state_machine_arn_override"] == CURRENT_ARN

    def test_trigger_input_is_replayed(self, resolver):
        import pipelines.api.routes.retry_execution as mod

        sqs = _wire(mod)
        with patch("pipelines.api.routes.retry_execution.publish_detail"):
            _resolve(resolver, _make_event(None))

        event = _sent_event(sqs)
        assert event["detail"]["re_driven_from"] == EXEC_ID
        # With no stored original envelope the Re-run rebuilds one: the persisted trigger
        # input is its `params`, and its origin says this is a Re-run.
        envelope = event["detail"]["envelope"]
        assert envelope["params"] == {"foo": "bar"}
        assert envelope["origin"]["kind"] == "rerun"

    def test_no_api_side_start_execution(self, resolver):  # noqa: ARG002 — fixture wires the module
        """The retry route never calls sfn:StartExecution — the module
        does not even hold an SFN client."""
        import pipelines.api.routes.retry_execution as mod

        with open(mod.__file__) as fh:
            source = fh.read()
        assert "start_execution" not in source
        assert "stepfunctions" not in source

    def test_unresolved_referent_is_flagged_not_blocked(self, resolver):
        """Original consumed input assets but the trigger input no longer resolves
        (no inline payload, no S3 uri): the Re-run still starts (the pipeline
        trigger reconstructs input) and flags `trigger_input_unresolved` so the
        UI can warn — it does NOT hard-block."""
        import pipelines.api.routes.retry_execution as mod

        broken = Execution(
            execution_id=EXEC_ID,
            tenant_id=TENANT_ID,
            pipeline_id=PIPELINE_ID,
            pipeline_name="my-pipeline",
            status=ExecutionStatus.FAILED,
            execution_arn=f"arn:aws:states:us-east-1:123456789012:execution:mlake-dev-pipeline-x:{EXEC_ID}",
            sfn_version_arn=VERSION_ARN,
            start_time=_iso_ago(120),
            input_subjects=[{"kind": "asset", "assetId": "a-1"}],
            trigger_input=None,
            trigger_input_uri=None,
        )
        sqs = _wire(mod, execution=broken)

        with patch("pipelines.api.routes.retry_execution.publish_detail"):
            result = _resolve(resolver, _make_event(None))
        assert result["statusCode"] == 202
        assert result["body"]["data"]["triggerInputUnresolved"] is True
        assert sqs.send_message.called
        subject = _sent_event(sqs)["detail"]["envelope"]["subject"]
        assert subject["assetId"] == "a-1"
