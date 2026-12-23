"""Moto-backed tests for the pipeline lifecycle API routes.

Covers tasks 11.1–11.5:

* :mod:`pipelines.api.routes.create_pipeline` — draft vs deploy flow.
* :mod:`pipelines.api.routes.redeploy_pipeline` — lock acquisition.
* :mod:`pipelines.api.routes.test_pipeline` — sync Lambda invoke.
* :mod:`pipelines.api.routes.delete_pipeline` — sync vs async teardown.
* :mod:`pipelines.api.routes.get_pipeline` — deployment enrichment.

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

# ---------------------------------------------------------------------------
# Test constants
# ---------------------------------------------------------------------------

PIPELINES_TABLE = "test-pipelines"
DEPLOY_FN_ARN = "arn:aws:lambda:us-east-1:123456789012:function:test-deploy-pipeline"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


class _MockContext:
    """Minimal stand-in for :class:`shared_utilities.request_context.RequestContext`."""

    tenant_id = TENANT_ID
    user_id = USER_ID
    raw_claims: dict = {}  # noqa: RUF012 — test stand-in; routes read ctx.raw_claims


# ---------------------------------------------------------------------------
# Infrastructure helpers
# ---------------------------------------------------------------------------


def _create_pipelines_table() -> None:
    """Create a pipelines table matching the production PK/SK + GSI2 schema."""
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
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


def _reset_route_singletons() -> None:
    """Clear module-level lazy singletons on each lifecycle route module."""
    import pipelines.api.routes.create_pipeline as cp
    import pipelines.api.routes.delete_pipeline as dp
    import pipelines.api.routes.get_pipeline as gp
    import pipelines.api.routes.redeploy_pipeline as rp
    import pipelines.api.routes.test_pipeline as tp

    for mod in (cp, rp, tp, dp, gp):
        if hasattr(mod, "_repository"):
            mod._repository = None
        if hasattr(mod, "_lambda_client"):
            mod._lambda_client = None


def _build_app():
    """Build a fresh resolver wired with every lifecycle route."""
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    from pipelines.api.routes.create_pipeline import register_create_pipeline_route
    from pipelines.api.routes.delete_pipeline import register_delete_pipeline_route
    from pipelines.api.routes.get_pipeline import register_get_pipeline_route
    from pipelines.api.routes.redeploy_pipeline import register_redeploy_pipeline_route
    from pipelines.api.routes.test_pipeline import register_test_pipeline_route
    from shared_utilities import register_exception_handlers

    app = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(app)
    register_create_pipeline_route(app)
    # Register the more specific /deploy and /test routes BEFORE the
    # generic /{pipelineId} routes (path ordering rule).
    register_redeploy_pipeline_route(app)
    register_test_pipeline_route(app)
    register_get_pipeline_route(app)
    register_delete_pipeline_route(app)
    return app


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event for the given ``path``."""
    parts = path.strip("/").split("/")
    path_params: dict[str, str] = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        path_params["pipelineId"] = parts[1]

    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params or None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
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


def _resolve(app, event: dict) -> dict:
    """Resolve an event with a patched request context. Returns ``{statusCode, body}``."""
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch(
            "pipelines.api.routes.create_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.redeploy_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.test_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.delete_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
        patch(
            "pipelines.api.routes.get_pipeline.get_current_context",
            return_value=_MockContext(),
        ),
    ):
        response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


def _sample_body(**overrides) -> dict:
    """Build a valid ``POST /pipelines`` body with a trigger + action node."""
    body: dict = {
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


def _seed_pipeline(**overrides) -> str:
    """Seed a pipeline row directly via the repository. Returns the pipeline_id."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    from shared_utilities import new_id

    defaults: dict = {
        "pipeline_id": new_id(),
        "tenant_id": TENANT_ID,
        "name": f"seeded-{new_id()[:8]}",
        "description": "",
        "active": False,
        "status": DeploymentStatus.DEPLOYED,
        "configuration": PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        "version_token": "seed-token",
    }
    defaults.update(overrides)

    pipeline = Pipeline(**defaults)
    repo = PipelineRepository(PIPELINES_TABLE)
    repo.create(TENANT_ID, pipeline)
    return pipeline.pipeline_id


def _install_mock_lambda_client(mock_client: MagicMock) -> None:
    """Patch the module-level ``_lambda_client`` on every lifecycle route."""
    import pipelines.api.routes.create_pipeline as cp
    import pipelines.api.routes.delete_pipeline as dp
    import pipelines.api.routes.redeploy_pipeline as rp
    import pipelines.api.routes.test_pipeline as tp

    cp._lambda_client = mock_client
    rp._lambda_client = mock_client
    tp._lambda_client = mock_client
    dp._lambda_client = mock_client


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch):
    """Start a moto-backed DynamoDB sandbox and return a configured resolver."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("DEPLOY_PIPELINE_FN_ARN", DEPLOY_FN_ARN)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PipelineLifecycle")

    with mock_aws():
        _create_pipelines_table()
        _reset_route_singletons()
        resolver = _build_app()
        with patch("shared_utilities.events.publish_event"):
            yield resolver
        _reset_route_singletons()


# ===========================================================================
# 11.1 — CREATE (draft path)
# ===========================================================================


class TestCreatePipelineDraft:
    """The ``deploy=false`` path."""

    def test_deploy_false_creates_draft_status_201(self, app) -> None:
        """Draft-only create returns 201 and never invokes the Deploy Lambda."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines", body=_sample_body(deploy=False))
        result = _resolve(app, event)

        assert result["statusCode"] == 201
        data = result["body"]["data"]
        assert data["status"] == "draft"
        assert "pipelineId" in data
        # No versionToken leaks on the draft path.
        assert "versionToken" not in data
        mock_client.invoke.assert_not_called()

    def test_deploy_false_does_not_generate_version_token(self, app) -> None:
        """Draft persists without ``versionToken`` in DynamoDB."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines", body=_sample_body(deploy=False))
        result = _resolve(app, event)
        pipeline_id = result["body"]["data"]["pipelineId"]

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        item = table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
            "Item"
        ]
        assert "version_token" not in item
        assert item["status"] == "draft"

    def test_deploy_false_publishes_pipeline_created_event(self, app) -> None:
        """``PipelineCreated`` is published even for the draft path."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        with patch("pipelines.api.routes.create_pipeline.publish_event") as mock_publish:
            event = _make_event("POST", "/pipelines", body=_sample_body(deploy=False))
            result = _resolve(app, event)

        assert result["statusCode"] == 201
        assert mock_publish.called
        args, _ = mock_publish.call_args
        published = args[0]
        assert type(published).__name__ == "PipelineCreated"


# ===========================================================================
# 11.1 — CREATE (deploy path)
# ===========================================================================


class TestCreatePipelineDeploy:
    """The ``deploy=true`` path."""

    def test_deploy_true_returns_202_with_version_token(self, app) -> None:
        """Deploy-on-create returns 202 + initializing + version_token."""
        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines", body=_sample_body(deploy=True))
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["status"] == "initializing"
        assert "pipelineId" in data
        assert isinstance(data["versionToken"], str)
        assert len(data["versionToken"]) >= 16

    def test_deploy_true_persists_initializing_status_and_version_token(self, app) -> None:
        """The row in DynamoDB holds status=initializing and the matching token."""
        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines", body=_sample_body(deploy=True))
        result = _resolve(app, event)
        pipeline_id = result["body"]["data"]["pipelineId"]
        response_token = result["body"]["data"]["versionToken"]

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        item = table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
            "Item"
        ]
        assert item["status"] == "initializing"
        assert item["version_token"] == response_token

    def test_deploy_true_async_invokes_deploy_lambda(self, app) -> None:
        """``InvocationType='Event'`` with ``action=deploy`` and required fields."""
        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines", body=_sample_body(deploy=True))
        result = _resolve(app, event)
        pipeline_id = result["body"]["data"]["pipelineId"]
        version_token = result["body"]["data"]["versionToken"]

        mock_client.invoke.assert_called_once()
        kwargs = mock_client.invoke.call_args.kwargs
        assert kwargs["FunctionName"] == DEPLOY_FN_ARN
        assert kwargs["InvocationType"] == "Event"
        payload = json.loads(kwargs["Payload"].decode("utf-8"))
        assert payload["action"] == "deploy"
        assert payload["pipeline_id"] == pipeline_id
        assert payload["tenant_id"] == TENANT_ID
        assert payload["version_token"] == version_token

    def test_deploy_payload_names_the_requester(self, app, monkeypatch) -> None:
        """The worker has no request context: the API sends who asked, by name."""
        monkeypatch.setattr(_MockContext, "raw_claims", {"displayName": "Ann Smith"})
        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        _resolve(app, _make_event("POST", "/pipelines", body=_sample_body(deploy=True)))

        payload = json.loads(mock_client.invoke.call_args.kwargs["Payload"].decode("utf-8"))
        assert payload["user_id"] == USER_ID
        assert payload["user_label"] == "Ann Smith"

    def test_malformed_payload_returns_422(self, app) -> None:
        """Missing required ``name`` field → 422 from the Pydantic handler."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        # POST with an empty body (no 'name') — triggers Pydantic validation.
        event = _make_event("POST", "/pipelines", body={})
        result = _resolve(app, event)

        # Powertools validation surfaces as 422 when ``enable_validation=True``
        # on the resolver. Accept 400 as well since some helpers coerce
        # Pydantic failures through the shared exception handler to 400.
        assert result["statusCode"] in (400, 422)
        mock_client.invoke.assert_not_called()


# ===========================================================================
# 11.2 — REDEPLOY
# ===========================================================================


class TestRedeployPipeline:
    def _seed_and_redeploy(self, app, *, status: str) -> dict:
        from domain.models import DeploymentStatus

        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        pipeline_id = _seed_pipeline(status=DeploymentStatus(status), version_token="seed-token")
        event = _make_event("POST", f"/pipelines/{pipeline_id}/deploy", body={})
        result = _resolve(app, event)
        return {"pipeline_id": pipeline_id, "result": result, "lambda": mock_client}

    def test_redeploy_from_deployed_returns_202(self, app) -> None:
        outcome = self._seed_and_redeploy(app, status="deployed")
        assert outcome["result"]["statusCode"] == 202
        data = outcome["result"]["body"]["data"]
        assert data["status"] == "initializing"
        assert data["versionToken"] != "seed-token"

    def test_redeploy_from_draft_returns_202(self, app) -> None:
        outcome = self._seed_and_redeploy(app, status="draft")
        assert outcome["result"]["statusCode"] == 202

    def test_redeploy_from_failed_returns_202(self, app) -> None:
        outcome = self._seed_and_redeploy(app, status="failed")
        assert outcome["result"]["statusCode"] == 202

    @pytest.mark.parametrize(
        "status",
        ["initializing", "provisioning", "deleting"],
    )
    def test_redeploy_rejected_from_mid_transition_status_returns_409(
        self, app, status: str
    ) -> None:
        """Mid-transition statuses surface 409 + PIPE_LOCK_CONFLICT."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(status=DeploymentStatus(status), version_token="seed-token")
        event = _make_event("POST", f"/pipelines/{pipeline_id}/deploy", body={})
        result = _resolve(app, event)

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "PIPE_LOCK_CONFLICT"
        mock_client.invoke.assert_not_called()

    def test_redeploy_unknown_pipeline_returns_404(self, app) -> None:
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines/no-such-pipe/deploy", body={})
        result = _resolve(app, event)

        assert result["statusCode"] == 404
        mock_client.invoke.assert_not_called()

    def test_redeploy_rotates_version_token(self, app) -> None:
        """Redeploy rotates the token in DynamoDB and invokes Lambda with the new one."""
        outcome = self._seed_and_redeploy(app, status="deployed")
        pipeline_id = outcome["pipeline_id"]
        mock_client = outcome["lambda"]

        response_token = outcome["result"]["body"]["data"]["versionToken"]
        assert response_token != "seed-token"

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        item = table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
            "Item"
        ]
        assert item["version_token"] == response_token

        payload = json.loads(mock_client.invoke.call_args.kwargs["Payload"].decode())
        assert payload["version_token"] == response_token

    def test_redeploy_async_invokes_deploy_lambda(self, app) -> None:
        outcome = self._seed_and_redeploy(app, status="deployed")
        mock_client = outcome["lambda"]
        kwargs = mock_client.invoke.call_args.kwargs
        assert kwargs["InvocationType"] == "Event"
        payload = json.loads(kwargs["Payload"].decode("utf-8"))
        assert payload["action"] == "deploy"

    def test_redeploy_payload_names_the_requester(self, app, monkeypatch) -> None:
        monkeypatch.setattr(_MockContext, "raw_claims", {"displayName": "Ann Smith"})
        outcome = self._seed_and_redeploy(app, status="deployed")
        payload = json.loads(outcome["lambda"].invoke.call_args.kwargs["Payload"].decode())
        assert payload["user_label"] == "Ann Smith"


# ===========================================================================
# 11.3 — TEST
# ===========================================================================


class TestTestPipelineRoute:
    @staticmethod
    def _seed_deployed_pipeline() -> str:
        from domain.models import DeploymentStatus

        return _seed_pipeline(
            status=DeploymentStatus.DEPLOYED,
            version_token="seed-token",
            state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:pipe",
            lambda_arns={"transcode": "arn:aws:lambda:us-east-1:123:function:x"},
        )

    @staticmethod
    def _fake_deploy_response(payload: dict) -> dict:
        """Build a fake ``lambda:Invoke`` response with ``payload`` encoded."""
        stream = MagicMock()
        stream.read.return_value = json.dumps(payload).encode("utf-8")
        return {"StatusCode": 200, "Payload": stream}

    def test_test_action_syncs_invokes_deploy_lambda(self, app) -> None:
        mock_client = MagicMock()
        mock_client.invoke.return_value = self._fake_deploy_response(
            {
                "status": "started",
                "execution_arn": "arn:test:exec",
                "test_execution_id": "tx-123",
            }
        )
        _install_mock_lambda_client(mock_client)

        pipeline_id = self._seed_deployed_pipeline()
        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/test",
            body={"test_payload": {"foo": "bar"}},
        )
        _resolve(app, event)

        kwargs = mock_client.invoke.call_args.kwargs
        assert kwargs["FunctionName"] == DEPLOY_FN_ARN
        assert kwargs["InvocationType"] == "RequestResponse"
        payload = json.loads(kwargs["Payload"].decode("utf-8"))
        assert payload["action"] == "test"
        assert payload["pipeline_id"] == pipeline_id
        assert payload["test_payload"] == {"foo": "bar"}
        assert payload["start_from"] is None
        assert payload["stop_at"] is None
        assert payload["timeout_seconds"] == 600

    def test_test_action_forwards_start_from_and_stop_at(self, app) -> None:
        mock_client = MagicMock()
        mock_client.invoke.return_value = self._fake_deploy_response(
            {"status": "started", "execution_arn": "arn:test:exec"}
        )
        _install_mock_lambda_client(mock_client)

        pipeline_id = self._seed_deployed_pipeline()
        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/test",
            body={
                "test_payload": {},
                "start_from": "n_def67890",
                "stop_at": "n_final",
                "timeout_seconds": 120,
            },
        )
        _resolve(app, event)

        payload = json.loads(mock_client.invoke.call_args.kwargs["Payload"].decode())
        assert payload["start_from"] == "n_def67890"
        assert payload["stop_at"] == "n_final"
        assert payload["timeout_seconds"] == 120

    def test_test_action_returns_202_with_execution_arn(self, app) -> None:
        mock_client = MagicMock()
        mock_client.invoke.return_value = self._fake_deploy_response(
            {
                "status": "started",
                "execution_arn": "arn:aws:states:us-east-1:123:execution:test",
                "test_execution_id": "tx-42",
                "ephemeral_sfn_arn": "arn:aws:states:us-east-1:123:stateMachine:tx-sfn",
            }
        )
        _install_mock_lambda_client(mock_client)

        pipeline_id = self._seed_deployed_pipeline()
        event = _make_event("POST", f"/pipelines/{pipeline_id}/test", body={"test_payload": {}})
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["executionArn"] == "arn:aws:states:us-east-1:123:execution:test"
        assert data["testExecutionId"] == "tx-42"
        assert data["status"] == "started"

    def test_test_action_function_error_returns_500(self, app) -> None:
        """A ``FunctionError=Handled`` response surfaces as 500."""
        mock_client = MagicMock()
        stream = MagicMock()
        stream.read.return_value = json.dumps(
            {"errorType": "DeployError", "errorMessage": "boom"}
        ).encode("utf-8")
        mock_client.invoke.return_value = {
            "StatusCode": 200,
            "FunctionError": "Handled",
            "Payload": stream,
        }
        _install_mock_lambda_client(mock_client)

        pipeline_id = self._seed_deployed_pipeline()
        event = _make_event("POST", f"/pipelines/{pipeline_id}/test", body={"test_payload": {}})
        result = _resolve(app, event)

        assert result["statusCode"] == 500

    def test_test_action_unknown_pipeline_returns_404(self, app) -> None:
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        event = _make_event("POST", "/pipelines/no-such-pipe/test", body={"test_payload": {}})
        result = _resolve(app, event)

        assert result["statusCode"] == 404
        mock_client.invoke.assert_not_called()

    @pytest.mark.parametrize("invalid_timeout", [29, 901])
    def test_test_action_timeout_out_of_range_returns_422(self, app, invalid_timeout: int) -> None:
        """``timeout_seconds`` is constrained to 30..900 inclusive."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        pipeline_id = self._seed_deployed_pipeline()
        event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/test",
            body={"test_payload": {}, "timeout_seconds": invalid_timeout},
        )
        result = _resolve(app, event)

        assert result["statusCode"] in (400, 422)
        mock_client.invoke.assert_not_called()


# ===========================================================================
# 11.4 — DELETE
# ===========================================================================


class TestDeletePipelineRoute:
    def test_delete_draft_pipeline_synchronous_204(self, app) -> None:
        """Draft pipelines (no deployed resources) delete synchronously → 204."""
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DRAFT,
            version_token="seed-token",
            state_machine_arn=None,
            lambda_arns={},
        )
        event = _make_event("DELETE", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 204
        mock_client.invoke.assert_not_called()

        # Record is actually gone.
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
        item = table.get_item(
            Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"}
        ).get("Item")
        assert item is None

    def test_delete_deployed_pipeline_async_202(self, app) -> None:
        """Deployed pipelines are async-undeployed → 202 + Lambda invocation."""
        mock_client = MagicMock()
        mock_client.invoke.return_value = {"StatusCode": 202}
        _install_mock_lambda_client(mock_client)

        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DEPLOYED,
            version_token="seed-token",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:pipe",
            lambda_arns={"transcode": "arn:aws:lambda:us-east-1:123:function:x"},
        )
        event = _make_event("DELETE", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["status"] == "deleting"
        assert data["versionToken"] != "seed-token"

        kwargs = mock_client.invoke.call_args.kwargs
        assert kwargs["InvocationType"] == "Event"
        payload = json.loads(kwargs["Payload"].decode("utf-8"))
        assert payload["action"] == "undeploy"
        assert payload["final_status"] == "deleted"
        assert payload["pipeline_id"] == pipeline_id

    def test_delete_deleting_pipeline_returns_409(self, app) -> None:
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DELETING,
            version_token="seed-token",
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:pipe",
        )
        event = _make_event("DELETE", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "PIPE_LOCK_CONFLICT"
        mock_client.invoke.assert_not_called()

    def test_delete_unknown_pipeline_returns_404(self, app) -> None:
        mock_client = MagicMock()
        _install_mock_lambda_client(mock_client)

        event = _make_event("DELETE", "/pipelines/no-such-pipe")
        result = _resolve(app, event)

        assert result["statusCode"] == 404
        mock_client.invoke.assert_not_called()


# ===========================================================================
# 11.5 — GET (deployment enrichment)
# ===========================================================================


class TestGetPipelineEnrichment:
    def test_get_failed_pipeline_includes_deployment_error(self, app) -> None:
        from domain.models import DeploymentStatus

        err = {
            "code": "PIPE_PROVISION_LAMBDA",
            "stage": "processing_nodes",
            "message": "Lambda CreateFunction failed",
            "timestamp": "2025-01-01T00:00:00Z",
        }
        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.FAILED,
            version_token="seed-token",
            deployment_error=err,
        )
        event = _make_event("GET", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["status"] == "failed"
        assert data["deploymentError"] == err

    def test_get_deployed_pipeline_includes_resource_summary(self, app) -> None:
        from domain.models import DeploymentStatus

        manifest = {
            "sfn_arn": "arn:aws:states:us-east-1:123:stateMachine:pipe",
            "lambdas": {
                "n_a": {"arn": "arn:aws:lambda:us-east-1:123:function:a"},
                "n_b": {"arn": "arn:aws:lambda:us-east-1:123:function:b"},
            },
            "triggers": {
                "n_t": {"arn": "arn:aws:events:us-east-1:123:rule/r"},
            },
        }
        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DEPLOYED,
            version_token="seed-token",
            state_machine_arn=manifest["sfn_arn"],
            resource_manifest=manifest,
        )
        event = _make_event("GET", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["resourceSummary"] == {
            "sfnArn": manifest["sfn_arn"],
            "lambdaCount": 2,
            "triggerCount": 1,
        }

    def test_get_deployed_pipeline_has_changes_false_when_config_matches(self, app) -> None:
        """has_changes is False when the saved config matches the deployed manifest."""
        from domain.incremental import compute_config_hash, compute_graph_hash
        from domain.models import (
            DeploymentStatus,
            EdgeConfig,
            ExecutionPattern,
            NodeCategory,
            NodeConfig,
            PipelineConfiguration,
            PipelineSettings,
        )

        nodes = [
            NodeConfig(
                instance_id="n_a",
                node_type="source-media-info",
                alias="a",
                category=NodeCategory.MEDIA_PROCESSING,
                execution_pattern=ExecutionPattern.LAMBDA,
                version="1.0.0",
                configuration={"quality": "high"},
            ),
        ]
        edges: list[EdgeConfig] = []
        config = PipelineConfiguration(nodes=nodes, edges=edges, settings=PipelineSettings())
        manifest = {
            "sfn_arn": "arn:aws:states:us-east-1:123:stateMachine:pipe",
            "graph_hash": compute_graph_hash(nodes, edges),
            "lambdas": {
                "n_a": {
                    "arn": "arn:aws:lambda:us-east-1:123:function:a",
                    "node_instance_id": "n_a",
                    "node_type": "source-media-info",
                    "version": "1.0.0",
                    "config_hash": compute_config_hash({"quality": "high"}),
                },
            },
            "triggers": {},
        }
        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DEPLOYED,
            configuration=config,
            resource_manifest=manifest,
        )
        result = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert result["statusCode"] == 200
        assert result["body"]["data"]["hasChanges"] is False

    def test_get_deployed_pipeline_has_changes_true_when_config_drifts(self, app) -> None:
        """has_changes is True when a node's user config differs from the manifest."""
        from domain.incremental import compute_graph_hash
        from domain.models import (
            DeploymentStatus,
            EdgeConfig,
            ExecutionPattern,
            NodeCategory,
            NodeConfig,
            PipelineConfiguration,
            PipelineSettings,
        )

        nodes = [
            NodeConfig(
                instance_id="n_a",
                node_type="source-media-info",
                alias="a",
                category=NodeCategory.MEDIA_PROCESSING,
                execution_pattern=ExecutionPattern.LAMBDA,
                version="1.0.0",
                configuration={"quality": "ultra"},  # edited since deploy
            ),
        ]
        edges: list[EdgeConfig] = []
        config = PipelineConfiguration(nodes=nodes, edges=edges, settings=PipelineSettings())
        manifest = {
            "sfn_arn": "arn:aws:states:us-east-1:123:stateMachine:pipe",
            "graph_hash": compute_graph_hash(nodes, edges),  # topology unchanged
            "lambdas": {
                "n_a": {
                    "arn": "arn:aws:lambda:us-east-1:123:function:a",
                    "node_instance_id": "n_a",
                    "node_type": "source-media-info",
                    "version": "1.0.0",
                    # config_hash of the OLD config ("high") — now drifted.
                    "config_hash": "stale-config-hash",
                },
            },
            "triggers": {},
        }
        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.DEPLOYED,
            configuration=config,
            resource_manifest=manifest,
        )
        result = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert result["statusCode"] == 200
        assert result["body"]["data"]["hasChanges"] is True

    def test_get_provisioning_pipeline_includes_current_stage(self, app) -> None:
        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(
            status=DeploymentStatus.PROCESSING_NODES,
            version_token="seed-token",
        )
        event = _make_event("GET", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["currentStage"] == "processing_nodes"

    def test_get_draft_pipeline_has_no_enrichment(self, app) -> None:
        from domain.models import DeploymentStatus

        pipeline_id = _seed_pipeline(status=DeploymentStatus.DRAFT)
        event = _make_event("GET", f"/pipelines/{pipeline_id}")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert "deploymentError" not in data or data["deploymentError"] is None
        assert "resourceSummary" not in data
        assert "currentStage" not in data
