"""E2E integration test for the manual trigger API endpoint.

Start-path convergence: POST
/pipelines/{id}/executions VALIDATES and then **enqueues** the start through
the pipeline's trigger SQS queue — it never calls ``sfn:StartExecution``.
These tests exercise the route end-to-end against moto DynamoDB + SQS and
assert the enqueued ``PipelineTriggerRequested`` message carries the start
directives the trigger worker honours.

"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines"
TENANT_ID = "tenant-e2e"
USER_ID = "user-e2e"
REGION = "us-east-1"
TRIGGER_QUEUE_NAME = "mlake-dev-pipe-e2e-trigger"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_pipelines_table():
    """Create the pipelines DynamoDB table with the same schema as production."""
    dynamodb = boto3.resource("dynamodb", region_name=REGION)
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_trigger_queue() -> tuple[str, str]:
    """Create the pipeline's trigger SQS queue. Returns (queue_url, queue_arn)."""
    sqs = boto3.client("sqs", region_name=REGION)
    resp = sqs.create_queue(QueueName=TRIGGER_QUEUE_NAME)
    queue_url = resp["QueueUrl"]
    attrs = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])
    return queue_url, attrs["Attributes"]["QueueArn"]


# ---------------------------------------------------------------------------
# Mock context
# ---------------------------------------------------------------------------


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _extract_path_params(path: str) -> dict | None:
    parts = path.strip("/").split("/")
    params = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        params["pipelineId"] = parts[1]
    return params if params else None


def _seed_pipeline(
    table_name: str,
    pipeline_id: str,
    *,
    status: str = "deployed",
    state_machine_arn: str | None = None,
    trigger_queue_arn: str | None = None,
) -> None:
    """Insert a pipeline record directly into DynamoDB for testing."""
    table = boto3.resource("dynamodb", region_name=REGION).Table(table_name)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"PIPELINE#{pipeline_id}",
            "GSI2PK": f"TENANT#{TENANT_ID}#NAME",
            "GSI2SK": f"test-pipeline-{pipeline_id}",
            "Type": "PIPELINE",
            "pipeline_id": pipeline_id,
            "tenant_id": TENANT_ID,
            "name": f"test-pipeline-{pipeline_id}",
            "description": "E2E test pipeline",
            "active": True,
            "status": status,
            "current_version": 1,
            "state_machine_arn": state_machine_arn or "",
            "lambda_arns": {},
            "lambda_role_arns": {},
            "eventbridge_rule_arns": {},
            # The trigger route enqueues through the pipeline's trigger queue
            # — resolved from the provisioner-recorded queue ARNs.
            "sqs_queue_arns": (
                {TRIGGER_QUEUE_NAME: trigger_queue_arn} if trigger_queue_arn else {}
            ),
            "scheduler_arns": {},
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instance_id": "n_trigger01",
                            "node_type": "manual-trigger",
                            "alias": "manual_trigger",
                            "category": "trigger",
                            "execution_pattern": "lambda",
                            "position": {"x": 0, "y": 0},
                            "configuration": {},
                        },
                    ],
                    "edges": [],
                    "settings": {
                        "auto_start": False,
                        "retry_attempts": 3,
                        "timeout": 3600,
                        "max_concurrent_executions": 40,
                    },
                }
            ),
            "created_at": "1700000000",
            "updated_at": "1700000000",
        }
    )


def _resolve(app, event: dict) -> dict:
    """Resolve an event through the app with mocked context."""
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch(
            "pipelines.api.routes.trigger_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch("shared_utilities.events.publish_event"),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


def _receive_all_messages(queue_url: str) -> list[dict]:
    """Drain the trigger queue and return parsed message bodies."""
    sqs = boto3.client("sqs", region_name=REGION)
    messages: list[dict] = []
    while True:
        resp = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
        batch = resp.get("Messages", [])
        if not batch:
            break
        for msg in batch:
            messages.append(json.loads(msg["Body"]))
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
    return messages


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch):
    """Create a resolver with the trigger_pipeline route registered,
    backed by moto-mocked DynamoDB and SQS."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()
        queue_url, queue_arn = _create_trigger_queue()

        import infra.trigger_enqueue as te
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.trigger_pipeline as tp
        from pipelines.api.routes.trigger_pipeline import register_trigger_pipeline_route
        from shared_utilities import register_exception_handlers

        # Reset lazy singletons so they pick up moto clients
        tp._repository = None
        te._sqs_client = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_trigger_pipeline_route(resolver)

        yield {"resolver": resolver, "queue_url": queue_url, "queue_arn": queue_arn}

        # Cleanup singletons
        tp._repository = None
        te._sqs_client = None


# ==================================================================
# POST /pipelines/{pipelineId}/executions — E2E Manual Trigger
# ==================================================================


class TestE2EManualTrigger:
    """E2E integration tests for the manual trigger API endpoint.

     on the CONVERGED start path:
    - 12.3: Manual trigger API requires authenticated API call with tenant context
    - the route enqueues through the trigger worker; no StartExecution
    """

    def test_trigger_deployed_pipeline_returns_202(self, app):
        """POST /pipelines/{id}/executions on a DEPLOYED pipeline returns 202 Accepted."""
        resolver = app["resolver"]
        pipeline_id = "pipe-deployed-001"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="deployed",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:sm",
            trigger_queue_arn=app["queue_arn"],
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={"input": {"key": "value"}},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert "executionId" in data
        assert data["pipelineId"] == pipeline_id
        assert data["queued"] is True

    def test_trigger_enqueues_through_trigger_worker(self, app):
        """The route enqueues a PipelineTriggerRequested message —
        the trigger worker (not the API) starts the execution."""
        resolver = app["resolver"]
        pipeline_id = "pipe-sqs-check"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="deployed",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:sm",
            trigger_queue_arn=app["queue_arn"],
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={"input": {"test": True}},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 202
        execution_id = result["body"]["data"]["executionId"]

        messages = _receive_all_messages(app["queue_url"])
        assert len(messages) == 1
        msg = messages[0]
        assert msg["source"] == "media-lake.pipelines"
        assert msg["detail-type"] == "PipelineTriggerRequested"
        detail = msg["detail"]
        assert detail["tenant_id"] == TENANT_ID
        assert detail["pipeline_id"] == pipeline_id
        assert detail["execution_name"] == execution_id
        # The subject and the params are separate fields now. `input` used to be one
        # free-form blob that meant the subject here and the trigger form on the
        # run-group path — the same field with two meanings, decided by producer.
        assert detail["envelope"]["schema"] == "trigger-output/3"
        assert detail["envelope"]["params"] == {"test": True}

    def test_trigger_nonexistent_pipeline_returns_404(self, app):
        """POST /pipelines/{id}/executions for a non-existent pipeline returns 404."""
        resolver = app["resolver"]

        event = _make_event(
            "POST",
            "/pipelines/nonexistent-pipeline/executions",
            body={},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 404

    def test_trigger_draft_pipeline_returns_400(self, app):
        """POST /pipelines/{id}/executions on a DRAFT pipeline returns 400.

        Only DEPLOYED pipelines can be triggered manually.
        """
        resolver = app["resolver"]
        pipeline_id = "pipe-draft-001"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="draft",
            state_machine_arn="",
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 400

    def test_trigger_with_tenant_context(self, app):
        """The enqueued start carries the authenticated tenant context."""
        resolver = app["resolver"]
        pipeline_id = "pipe-tenant-ctx"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="deployed",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:sm",
            trigger_queue_arn=app["queue_arn"],
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={"input": {}},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 202

        messages = _receive_all_messages(app["queue_url"])
        assert len(messages) == 1
        assert messages[0]["detail"]["tenant_id"] == TENANT_ID
        assert messages[0]["detail"]["triggered_by"] == USER_ID

    def test_trigger_with_empty_input(self, app):
        """Trigger with no input body defaults to empty input dict."""
        resolver = app["resolver"]
        pipeline_id = "pipe-empty-input"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="deployed",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:sm",
            trigger_queue_arn=app["queue_arn"],
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 202

        messages = _receive_all_messages(app["queue_url"])
        assert len(messages) == 1
        assert messages[0]["detail"]["envelope"]["params"] == {}

    def test_trigger_without_queue_returns_400(self, app):
        """A deployed pipeline without a trigger queue cannot start."""
        resolver = app["resolver"]
        pipeline_id = "pipe-no-queue"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="deployed",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:sm",
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 400

    def test_trigger_initializing_pipeline_returns_400(self, app):
        """POST /pipelines/{id}/executions on an INITIALIZING pipeline returns 400."""
        resolver = app["resolver"]
        pipeline_id = "pipe-initializing"

        _seed_pipeline(
            PIPELINES_TABLE,
            pipeline_id,
            status="initializing",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:test",
        )

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/executions",
            body={},
        )
        result = _resolve(resolver, event)

        assert result["statusCode"] == 400


class TestResolveTriggerQueueUrl:
    """Unit tests for resolve_trigger_queue_url (Issue 14 — manifest fallback).

    Regression: the deploy worker persists the trigger queue ARN in
    ``resource_manifest['sqs_queue_arn']`` (singular), but the deployed
    pipeline's top-level ``sqs_queue_arns`` dict is empty — so every start
    failed with "no trigger queue" even though the queue existed.
    """

    @staticmethod
    def _pipeline(sqs_queue_arns=None, resource_manifest=None):
        from types import SimpleNamespace

        return SimpleNamespace(
            sqs_queue_arns=sqs_queue_arns or {},
            resource_manifest=resource_manifest,
        )

    def test_resolves_from_plural_dict(self):
        from pipelines.infra.trigger_enqueue import resolve_trigger_queue_url

        p = self._pipeline(
            sqs_queue_arns={
                "ml2-dev-pipe-abc12345-trigger": "arn:aws:sqs:us-east-1:123:ml2-dev-pipe-abc12345-trigger"
            }
        )
        assert (
            resolve_trigger_queue_url(p)
            == "https://sqs.us-east-1.amazonaws.com/123/ml2-dev-pipe-abc12345-trigger"
        )

    def test_resolves_from_manifest_when_dict_empty(self):
        from pipelines.infra.trigger_enqueue import resolve_trigger_queue_url

        p = self._pipeline(
            sqs_queue_arns={},
            resource_manifest={
                "sqs_queue_arn": "arn:aws:sqs:us-east-1:123:ml2-dev-pipe-abc12345-trigger"
            },
        )
        assert (
            resolve_trigger_queue_url(p)
            == "https://sqs.us-east-1.amazonaws.com/123/ml2-dev-pipe-abc12345-trigger"
        )

    def test_none_when_no_queue_anywhere(self):
        from pipelines.infra.trigger_enqueue import resolve_trigger_queue_url

        assert resolve_trigger_queue_url(self._pipeline()) is None

    def test_manifest_dlq_not_mistaken_for_trigger(self):
        from pipelines.infra.trigger_enqueue import resolve_trigger_queue_url

        # A manifest carrying only a DLQ arn must not resolve as the trigger queue.
        p = self._pipeline(
            resource_manifest={
                "sqs_dlq_arn": "arn:aws:sqs:us-east-1:123:ml2-dev-pipe-abc12345-trigger-dlq"
            }
        )
        assert resolve_trigger_queue_url(p) is None
