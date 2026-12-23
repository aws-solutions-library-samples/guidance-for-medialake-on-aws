"""Unit tests for additional pipeline routes and lifecycle state machine.

Tests validate_pipeline, export_pipeline, clone_pipeline routes
and PipelineLifecycle domain service.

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

from domain.models import DeploymentStatus
from domain.services import PipelineLifecycle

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


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
    query_params: dict | None = None,
) -> dict:
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": query_params,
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
    return event


def _extract_path_params(path: str) -> dict | None:
    parts = path.strip("/").split("/")
    params = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        # Handle /pipelines/validate specially — no pipelineId
        if parts[1] == "validate":
            return None
        params["pipelineId"] = parts[1]
    return params if params else None


def _sample_create_body(**overrides) -> dict:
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
def app(monkeypatch):
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        # Reset lazy repository singletons
        import pipelines.api.routes.clone_pipeline as clp
        import pipelines.api.routes.create_pipeline as cp
        import pipelines.api.routes.export_pipeline as ep
        import pipelines.api.routes.get_pipeline as gp
        from pipelines.api.routes.clone_pipeline import register_clone_pipeline_route
        from pipelines.api.routes.create_pipeline import register_create_pipeline_route
        from pipelines.api.routes.export_pipeline import register_export_pipeline_route
        from pipelines.api.routes.get_pipeline import register_get_pipeline_route
        from pipelines.api.routes.validate_pipeline import register_validate_pipeline_route
        from shared_utilities import register_exception_handlers

        cp._repository = None
        gp._repository = None
        ep._repository = None
        clp._repository = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        # Register validate BEFORE pipelineId routes
        register_validate_pipeline_route(resolver)
        register_create_pipeline_route(resolver)
        register_get_pipeline_route(resolver)
        register_export_pipeline_route(resolver)
        register_clone_pipeline_route(resolver)

        yield resolver

        cp._repository = None
        gp._repository = None
        ep._repository = None
        clp._repository = None


def _resolve(app, event: dict) -> dict:
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch("shared_utilities.events.publish_event"),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# POST /pipelines/validate
# ==================================================================


class TestValidatePipeline:
    def test_validate_valid_pipeline(self, app):
        body = {
            "name": "valid-pipeline",
            "configuration": {
                "nodes": [
                    {
                        "instance_id": "n_a",
                        "node_type": "action-a",
                        "alias": "node_a",
                        "category": "media_processing",
                        "execution_pattern": "lambda",
                    },
                ],
                "edges": [],
            },
        }
        event = _make_event("POST", "/pipelines/validate", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["valid"] is True
        assert result["body"]["data"]["errors"] == []

    def test_node_type_that_is_not_a_catalog_id_is_rejected_at_the_boundary(self, app):
        """node_type is interpolated into the catalog URL path; a slash or a query
        must never get that far."""
        for bad in ("core/wait-for-async-job", "../nodes", "S3Copy", "s3 copy", "x?y=1"):
            body = {
                "name": "p",
                "configuration": {
                    "nodes": [
                        {
                            "instance_id": "n_a",
                            "node_type": bad,
                            "alias": "node_a",
                            "category": "media_processing",
                            "execution_pattern": "lambda",
                        }
                    ],
                    "edges": [],
                },
            }
            result = _resolve(app, _make_event("POST", "/pipelines/validate", body=body))
            assert result["statusCode"] in (400, 422), bad

    def test_validate_reports_a_node_setting_the_catalog_refuses(self, app, monkeypatch):
        """PIPE_035: a node's settings are checked against its catalog config schema."""
        import importlib

        schema = {
            "config_schema": {
                "type": "object",
                "properties": {"prompt": {"type": "string"}},
                "required": ["prompt"],
            },
            "parameters": [{"name": "prompt", "required": True}],
        }
        for mod_path in ("pipelines.api.routes._catalog", "routes._catalog"):
            try:
                mod = importlib.import_module(mod_path)
            except ImportError:
                continue
            monkeypatch.setattr(
                mod,
                "resolve_catalog_definitions",
                lambda types, versions=None: (dict.fromkeys(types, schema), set(types)),
            )
        body = {
            "name": "settings-check",
            "configuration": {
                "nodes": [
                    {
                        "instance_id": "n_a",
                        "node_type": "action-a",
                        "alias": "node_a",
                        "category": "media_processing",
                        "execution_pattern": "lambda",
                        "configuration": {},
                    }
                ],
                "edges": [],
            },
        }
        result = _resolve(app, _make_event("POST", "/pipelines/validate", body=body))
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["valid"] is False
        [error] = [e for e in data["errors"] if e["code"] == "PIPE_035"]
        assert error["instanceId"] == "n_a"
        assert "'prompt' is required" in error["message"]

    def test_validate_warns_self_review_without_refusing(self, app):
        """PIPE_SELF_REVIEW: a review trigger plus a review node is advice only."""
        body = {
            "name": "self-review",
            "configuration": {
                "nodes": [
                    {
                        "instance_id": "n_trig",
                        "node_type": "service-event-trigger",
                        "alias": "reviews",
                        "category": "trigger",
                        "execution_pattern": "eventbridge",
                        "configuration": {
                            "service": "media-lake.reviews",
                            "event_types": ["ReviewCreated"],
                        },
                    },
                    {
                        "instance_id": "n_qc",
                        "node_type": "human-review",
                        "alias": "qc",
                        "category": "review",
                        "execution_pattern": "lambda",
                        "configuration": {"reviewType": "qc"},
                    },
                ],
                "edges": [{"id": "e1", "source": "n_trig", "target": "n_qc"}],
            },
        }
        result = _resolve(app, _make_event("POST", "/pipelines/validate", body=body))
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        [warning] = [w for w in data["warnings"] if w["code"] == "PIPE_SELF_REVIEW"]
        assert "this pipeline's own reviews never start it" in warning["message"]
        assert not [e for e in data["errors"] if e["code"] == "PIPE_SELF_REVIEW"]

    def test_validate_pipeline_with_cycle(self, app):
        body = {
            "name": "cycle-pipeline",
            "configuration": {
                "nodes": [
                    {
                        "instance_id": "n_a",
                        "node_type": "action-a",
                        "alias": "node_a",
                        "category": "media_processing",
                        "execution_pattern": "lambda",
                    },
                    {
                        "instance_id": "n_b",
                        "node_type": "action-b",
                        "alias": "node_b",
                        "category": "media_processing",
                        "execution_pattern": "lambda",
                    },
                ],
                "edges": [
                    {"id": "e1", "source": "n_a", "target": "n_b", "data_type": "any"},
                    {"id": "e2", "source": "n_b", "target": "n_a", "data_type": "any"},
                ],
            },
        }
        event = _make_event("POST", "/pipelines/validate", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["valid"] is False
        assert any(e["code"] == "PIPE_006" for e in result["body"]["data"]["errors"])

    def test_validate_pipeline_with_invalid_name(self, app):
        body = {
            "name": "!!!",
            "configuration": {"nodes": [], "edges": []},
        }
        event = _make_event("POST", "/pipelines/validate", body=body)
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["valid"] is False
        assert any(e["code"] == "PIPE_004" for e in result["body"]["data"]["errors"])


# ==================================================================
# GET /pipelines/{pipelineId}/export
# ==================================================================


class TestExportPipeline:
    def test_export_existing_pipeline(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        event = _make_event("GET", f"/pipelines/{pipeline_id}/export")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["name"] == "test-pipeline"
        assert data["description"] == "A test pipeline"
        assert "configuration" in data
        assert "currentVersion" in data
        assert "createdAt" in data

    def test_export_nonexistent_returns_404(self, app):
        event = _make_event("GET", "/pipelines/nonexistent-id/export")
        result = _resolve(app, event)

        assert result["statusCode"] == 404


# ==================================================================
# POST /pipelines/{pipelineId}/clone
# ==================================================================


class TestClonePipeline:
    def test_clone_pipeline(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/clone",
            body={"name": "cloned-pipeline"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 201
        assert "pipelineId" in result["body"]["data"]
        assert result["body"]["data"]["status"] == "draft"
        assert result["body"]["data"]["pipelineId"] != pipeline_id

    def test_clone_nonexistent_returns_404(self, app):
        event = _make_event(
            "POST",
            "/pipelines/nonexistent-id/clone",
            body={"name": "cloned"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 404

    def test_clone_with_duplicate_name_rejected(self, app):
        _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body(name="original")))
        create2 = _resolve(
            app, _make_event("POST", "/pipelines", body=_sample_create_body(name="existing"))
        )
        pipeline_id = create2["body"]["data"]["pipelineId"]

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/clone",
            body={"name": "original"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 409
        assert "PIPE_003" in str(result["body"])

    def test_clone_with_invalid_name_rejected(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/clone",
            body={"name": "!!!"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 400

    def test_clone_preserves_configuration(self, app):
        create_result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
        pipeline_id = create_result["body"]["data"]["pipelineId"]

        clone_result = _resolve(
            app,
            _make_event(
                "POST",
                f"/pipelines/{pipeline_id}/clone",
                body={"name": "cloned-pipeline"},
            ),
        )
        cloned_id = clone_result["body"]["data"]["pipelineId"]

        # Fetch both and compare configurations
        original = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        cloned = _resolve(app, _make_event("GET", f"/pipelines/{cloned_id}"))

        orig_config = original["body"]["data"]["configuration"]
        clone_config = cloned["body"]["data"]["configuration"]
        assert orig_config == clone_config


# ==================================================================
# PipelineLifecycle state machine
# ==================================================================


class TestPipelineLifecycle:
    """Tests for the pipeline lifecycle state machine."""

    def setup_method(self):
        # Reset the class-level transitions cache between tests
        PipelineLifecycle._TRANSITIONS = {}

    def test_deployment_chain_transitions(self):
        """Each step in the deployment chain should be a valid transition."""
        chain = [
            DeploymentStatus.DRAFT,
            DeploymentStatus.INITIALIZING,
            DeploymentStatus.VALIDATING,
            DeploymentStatus.CREATING_RESOURCES,
            DeploymentStatus.PROCESSING_NODES,
            DeploymentStatus.BUILDING_ASL,
            DeploymentStatus.CREATING_STATE_MACHINE,
            DeploymentStatus.CREATING_EVENT_RULES,
            DeploymentStatus.FINALIZING,
            DeploymentStatus.DEPLOYED,
        ]
        for i in range(len(chain) - 1):
            assert PipelineLifecycle.validate_transition(chain[i], chain[i + 1]), (
                f"{chain[i]} → {chain[i + 1]} should be valid"
            )

    def test_deployed_to_paused(self):
        assert PipelineLifecycle.validate_transition(
            DeploymentStatus.DEPLOYED, DeploymentStatus.PAUSED
        )

    def test_paused_to_deployed(self):
        assert PipelineLifecycle.validate_transition(
            DeploymentStatus.PAUSED, DeploymentStatus.DEPLOYED
        )

    def test_any_to_deleting(self):
        for status in DeploymentStatus:
            assert PipelineLifecycle.validate_transition(status, DeploymentStatus.DELETING), (
                f"{status} → DELETING should be valid"
            )

    def test_any_to_failed(self):
        for status in DeploymentStatus:
            assert PipelineLifecycle.validate_transition(status, DeploymentStatus.FAILED), (
                f"{status} → FAILED should be valid"
            )

    def test_invalid_transition_draft_to_deployed(self):
        """Skipping deployment chain steps should be invalid."""
        assert not PipelineLifecycle.validate_transition(
            DeploymentStatus.DRAFT, DeploymentStatus.DEPLOYED
        )

    def test_invalid_transition_deployed_to_draft(self):
        assert not PipelineLifecycle.validate_transition(
            DeploymentStatus.DEPLOYED, DeploymentStatus.DRAFT
        )

    def test_get_valid_transitions_from_draft(self):
        transitions = PipelineLifecycle.get_valid_transitions(DeploymentStatus.DRAFT)
        assert DeploymentStatus.INITIALIZING in transitions
        assert DeploymentStatus.DELETING in transitions
        assert DeploymentStatus.FAILED in transitions
        assert DeploymentStatus.DEPLOYED not in transitions

    def test_get_valid_transitions_from_deployed(self):
        transitions = PipelineLifecycle.get_valid_transitions(DeploymentStatus.DEPLOYED)
        assert DeploymentStatus.PAUSED in transitions
        assert DeploymentStatus.DELETING in transitions
        assert DeploymentStatus.FAILED in transitions
        assert DeploymentStatus.INITIALIZING in transitions  # re-deploy

    def test_deployed_can_redeploy(self):
        """DEPLOYED → INITIALIZING should be valid for re-deployment."""
        assert PipelineLifecycle.validate_transition(
            DeploymentStatus.DEPLOYED, DeploymentStatus.INITIALIZING
        )
