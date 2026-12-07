"""Unit tests for draft pipeline creation (deploy flag).

Tests POST /pipelines with deploy=false (draft save), deploy=true (existing behavior),
and deploy omitted (defaults to true).

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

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
TENANT_ID = "tenant-test"
USER_ID = "user-test"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_pipelines_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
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


# ---------------------------------------------------------------------------
# Mock context
# ---------------------------------------------------------------------------


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID
    raw_claims: dict = {}  # noqa: RUF012 — test stand-in; routes read ctx.raw_claims


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event."""
    parts = path.strip("/").split("/")
    path_params = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        path_params["pipelineId"] = parts[1]

    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params or None,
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


def _sample_create_body(**overrides) -> dict:
    """Build a minimal create pipeline request body."""
    body = {
        "name": "test-pipeline",
        "description": "A test pipeline",
        "configuration": {
            "nodes": [
                {
                    "instance_id": "n_abc12345",
                    "node_type": "s3-trigger",
                    "alias": "s3_trigger",
                    "category": "trigger",
                    "execution_pattern": "lambda",
                    "position": {"x": 0, "y": 0},
                    "configuration": {},
                },
                {
                    "instance_id": "n_def67890",
                    "node_type": "transcode-video",
                    "alias": "transcode",
                    "category": "media_processing",
                    "execution_pattern": "lambda",
                    "position": {"x": 200, "y": 0},
                    "configuration": {},
                },
            ],
            "edges": [
                {
                    "id": "e_001",
                    "source": "n_abc12345",
                    "source_handle": "out",
                    "target": "n_def67890",
                    "target_handle": "in",
                    "data_type": "any",
                },
            ],
            "settings": {
                "auto_start": False,
                "retry_attempts": 3,
                "timeout": 3600,
                "max_concurrent_executions": 40,
            },
        },
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app_with_sfn(monkeypatch):
    """Create a resolver with create + get routes configured for draft tests.

    The fixture name is retained for backwards compatibility with the
    historical test design, but no Step Functions state machine is
    involved anymore. The previous ``PipelineCreator`` SFN was removed
    in a cleanup; deploy-path coverage now
    lives in ``tests/pipelines/test_pipeline_lifecycle_routes.py`` and
    ``tests/pipelines/test_lifecycle_integration.py`` which correctly
    mock the Deploy Lambda ``lambda.invoke`` call.
    """
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.create_pipeline as cp
        import pipelines.api.routes.get_pipeline as gp
        from pipelines.api.routes.create_pipeline import register_create_pipeline_route
        from pipelines.api.routes.get_pipeline import register_get_pipeline_route
        from shared_utilities import register_exception_handlers

        cp._repository = None
        cp._lambda_client = None
        gp._repository = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_create_pipeline_route(resolver)
        register_get_pipeline_route(resolver)

        yield resolver

        cp._repository = None
        cp._lambda_client = None
        gp._repository = None


def _resolve(app, event: dict) -> dict:
    """Resolve an event and return parsed response."""
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch(
            "pipelines.api.routes.create_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.get_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch("shared_utilities.events.publish_event"),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# POST /pipelines with deploy flag — draft pipeline creation
# ==================================================================


class TestDraftPipelineCreation:
    """Tests for draft pipeline creation via deploy=false flag.


    Coverage for the ``deploy=true`` path (HTTP 202 + async-invoke the
    Deploy Lambda) lives in ``test_pipeline_lifecycle_routes.py`` and
    ``test_lifecycle_integration.py`` — those suites correctly mock the
    ``lambda.invoke`` call. The previous ``PipelineCreator`` SFN has
    been removed in a cleanup.
    """

    def test_deploy_false_saves_as_draft_with_201(self, app_with_sfn):
        """POST /pipelines with deploy=false saves as DRAFT and returns HTTP 201."""
        mock_client = MagicMock()
        import pipelines.api.routes.create_pipeline as cp

        cp._lambda_client = mock_client

        body = _sample_create_body(deploy=False)
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app_with_sfn, event)

        assert result["statusCode"] == 201
        data = result["body"]["data"]
        assert data["status"] == "draft"
        assert "pipelineId" in data

    def test_deploy_false_does_not_invoke_deploy_lambda(self, app_with_sfn):
        """POST /pipelines with deploy=false must NOT invoke the Deploy Lambda."""
        mock_client = MagicMock()
        import pipelines.api.routes.create_pipeline as cp

        cp._lambda_client = mock_client

        body = _sample_create_body(deploy=False)
        event = _make_event("POST", "/pipelines", body=body)
        _resolve(app_with_sfn, event)

        mock_client.invoke.assert_not_called()

    def test_deploy_false_pipeline_persisted_with_draft_status(self, app_with_sfn):
        """Draft pipeline should be retrievable via GET with status=draft."""
        mock_client = MagicMock()
        import pipelines.api.routes.create_pipeline as cp

        cp._lambda_client = mock_client

        body = _sample_create_body(deploy=False)
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app_with_sfn, event)
        pipeline_id = result["body"]["data"]["pipelineId"]

        get_event = _make_event("GET", f"/pipelines/{pipeline_id}")
        get_result = _resolve(app_with_sfn, get_event)

        assert get_result["statusCode"] == 200
        assert get_result["body"]["data"]["status"] == "draft"
        assert get_result["body"]["data"]["name"] == "test-pipeline"

    def test_deploy_false_response_has_no_execution_arn(self, app_with_sfn):
        """Draft save response should not include execution_arn."""
        mock_client = MagicMock()
        import pipelines.api.routes.create_pipeline as cp

        cp._lambda_client = mock_client

        body = _sample_create_body(deploy=False)
        event = _make_event("POST", "/pipelines", body=body)
        result = _resolve(app_with_sfn, event)

        data = result["body"]["data"]
        assert "executionArn" not in data
