"""End-to-end lifecycle integration test for the pipeline subsystem.


Exercises every deploy-action code path in a single moto-backed test:

1. ``POST /pipelines`` with ``deploy=true`` → API kicks off the Deploy
   Lambda which runs the full four-tier provisioning and flips the
   pipeline to ``DEPLOYED``.
2. ``POST /pipelines/{id}/test`` → Deploy Lambda's ``test`` action
   creates an ephemeral SFN, reuses deployed Lambdas, and records a
   test execution.  The deployed manifest is untouched.
3. ``POST /pipelines/{id}/deploy`` (redeploy with a small config change
   on one node) → Deploy Lambda detects a config-only diff; the
   pipeline's ``config_hash`` changes, ``graph_hash`` is unchanged.
4. ``DELETE /pipelines/{id}`` → Deploy Lambda's ``undeploy`` action
   tears down every resource and clears the manifest.

The API layer's async ``lambda.invoke`` boundary is replaced with a
synchronous in-test dispatch so moto can observe every AWS call the
Deploy Lambda makes.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


TENANT = "tenant-lifecycle-int"
USER_ID = "user-lifecycle-int"
DEPLOY_FN_ARN = "arn:aws:lambda:us-east-1:123456789012:function:test-deploy-pipeline"


class _MockContext:
    """Minimal stand-in for :class:`shared_utilities.RequestContext`."""

    tenant_id = TENANT
    user_id = USER_ID
    # RequestContext exposes raw_claims (defaults to {}); create_pipeline's
    # _resolve_principal_type reads it, so the mock must carry it too.
    raw_claims: dict = {}


# ---------------------------------------------------------------------------
# In-test lambda-invoke dispatcher
# ---------------------------------------------------------------------------


def _make_dispatching_lambda_client(deploy_env, captured_invocations: list[dict]):
    """Return a mock boto3 Lambda client that dispatches synchronously.

    The real API layer calls ``lambda.invoke(FunctionName=..., InvocationType='Event'|'RequestResponse', Payload=...)``.
    Inside the test we intercept the call, decode the payload, and dispatch
    directly to ``deploy_pipeline`` / ``undeploy_pipeline`` / ``test_pipeline``
    so the full AWS-surface work runs under the same ``mock_aws`` context.

    Every invocation is recorded in ``captured_invocations`` so the test
    can assert the API sent the right payloads.
    """
    from pipelines.workers.deploy_pipeline.handler import (
        deploy_pipeline,
        test_pipeline,
        undeploy_pipeline,
    )

    def _invoke(**kwargs):
        payload_bytes = kwargs["Payload"]
        payload = json.loads(payload_bytes.decode("utf-8"))
        captured_invocations.append(
            {
                "function_name": kwargs.get("FunctionName"),
                "invocation_type": kwargs.get("InvocationType"),
                "payload": payload,
            }
        )

        action = payload.get("action")
        if action == "deploy":
            deploy_pipeline(
                payload,
                repo=deploy_env.repo,
                provisioner=deploy_env.provisioner,
                sfn_gen=deploy_env.sfn_gen,
                events_client=deploy_env.events_client,
                node_definitions=deploy_env.node_definitions,
            )
            return {
                "StatusCode": 202,
                "Payload": MagicMock(read=lambda: b""),
            }
        if action == "test":
            result = test_pipeline(
                payload,
                repo=deploy_env.repo,
                execution_repo=deploy_env.execution_repo,
                provisioner=deploy_env.provisioner,
                sfn_gen=deploy_env.sfn_gen,
                node_definitions=deploy_env.node_definitions,
            )
            return {
                "StatusCode": 200,
                "Payload": MagicMock(read=lambda r=result: json.dumps(r).encode("utf-8")),
            }
        if action == "undeploy":
            undeploy_pipeline(
                payload,
                repo=deploy_env.repo,
                provisioner=deploy_env.provisioner,
                events_client=deploy_env.events_client,
            )
            return {
                "StatusCode": 202,
                "Payload": MagicMock(read=lambda: b""),
            }
        raise AssertionError(f"Unexpected action in test dispatch: {action!r}")

    client = MagicMock()
    client.invoke.side_effect = _invoke
    return client


# ---------------------------------------------------------------------------
# API app wiring
# ---------------------------------------------------------------------------


def _build_app():
    """Build a resolver with every lifecycle route registered."""
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver

    from pipelines.api.routes.create_pipeline import register_create_pipeline_route
    from pipelines.api.routes.delete_pipeline import register_delete_pipeline_route
    from pipelines.api.routes.redeploy_pipeline import register_redeploy_pipeline_route
    from pipelines.api.routes.test_pipeline import register_test_pipeline_route
    from shared_utilities import register_exception_handlers

    app = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(app)
    register_create_pipeline_route(app)
    register_redeploy_pipeline_route(app)
    register_test_pipeline_route(app)
    register_delete_pipeline_route(app)
    return app


def _reset_route_singletons() -> None:
    """Clear module-level lazy singletons on each lifecycle route module."""
    import pipelines.api.routes.create_pipeline as cp
    import pipelines.api.routes.delete_pipeline as dp
    import pipelines.api.routes.redeploy_pipeline as rp
    import pipelines.api.routes.test_pipeline as tp

    for mod in (cp, rp, tp, dp):
        if hasattr(mod, "_repository"):
            mod._repository = None
        if hasattr(mod, "_lambda_client"):
            mod._lambda_client = None


def _install_mock_lambda_client(mock_client) -> None:
    import pipelines.api.routes.create_pipeline as cp
    import pipelines.api.routes.delete_pipeline as dp
    import pipelines.api.routes.redeploy_pipeline as rp
    import pipelines.api.routes.test_pipeline as tp

    cp._lambda_client = mock_client
    rp._lambda_client = mock_client
    tp._lambda_client = mock_client
    dp._lambda_client = mock_client


def _make_event(method: str, path: str, body: dict | None = None) -> dict:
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
    ):
        response = app.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


def _sample_create_body(deploy: bool = True, action_config: dict | None = None) -> dict:
    """Build a POST /pipelines body with a trigger + send-email action."""
    return {
        "name": f"lifecycle-{uuid.uuid4().hex[:8]}",
        "description": "Integration test pipeline",
        "deploy": deploy,
        "configuration": {
            "nodes": [
                {
                    "instance_id": "n_trigger01",
                    "node_type": "manual-trigger",
                    "alias": "manual",
                    "category": "trigger",
                    "execution_pattern": "lambda",
                    "position": {"x": 0, "y": 0},
                    "configuration": {
                        "trigger_type": "eventbridge",
                        "event_pattern": {"source": ["media-lake.test"]},
                    },
                },
                {
                    "instance_id": "n_send0001",
                    "node_type": "send-email",
                    "alias": "send_email",
                    "category": "media_processing",
                    "execution_pattern": "lambda",
                    "position": {"x": 200, "y": 0},
                    "configuration": action_config or {"subject": "v1"},
                },
            ],
            "edges": [
                {
                    "id": "e_001",
                    "source": "n_trigger01",
                    "source_handle": "out",
                    "target": "n_send0001",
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


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def env_and_app(monkeypatch: pytest.MonkeyPatch):
    """Start a moto sandbox with backing AWS resources + wired resolver."""
    from tests.pipelines._deploy_env import (
        PIPELINES_TABLE,
        build_deploy_env,
    )

    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("DEPLOY_PIPELINE_FN_ARN", DEPLOY_FN_ARN)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PipelineLifecycle")

    with mock_aws():
        deploy_env = build_deploy_env(["send-email"])
        _reset_route_singletons()
        resolver = _build_app()
        # Suppress real EventBridge publishing from the API layer to keep
        # assertions focused on the Deploy Lambda's publishes.
        with patch("pipelines.api.routes.create_pipeline.publish_event"):
            yield deploy_env, resolver
        _reset_route_singletons()


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


class TestFullLifecycleIntegration:
    """End-to-end deploy → test → redeploy → undeploy lifecycle."""

    def test_deploy_then_test_then_redeploy_then_undeploy_no_orphans(self, env_and_app) -> None:
        deploy_env, app = env_and_app
        captured_invocations: list[dict] = []

        # The Deploy Lambda publishes events through its own boto3 events
        # client; capture them via a spy.
        recorded_events: list[dict] = []

        class _EventSpy:
            def put_events(self, **kwargs):
                recorded_events.append(kwargs)
                return {"FailedEntryCount": 0, "Entries": []}

        deploy_env.events_client = _EventSpy()

        # Wire the synchronous dispatcher.
        mock_lambda = _make_dispatching_lambda_client(deploy_env, captured_invocations)
        _install_mock_lambda_client(mock_lambda)

        # -----------------------------------------------------------------
        # Create + deploy
        # -----------------------------------------------------------------
        create_body = _sample_create_body(deploy=True, action_config={"subject": "v1"})
        create_event = _make_event("POST", "/pipelines", body=create_body)
        create_result = _resolve(app, create_event)

        assert create_result["statusCode"] == 202, create_result
        created_data = create_result["body"]["data"]
        pipeline_id = created_data["pipelineId"]
        initial_version_token = created_data["versionToken"]
        assert created_data["status"] == "initializing"

        # The dispatcher ran the Deploy Lambda synchronously — pipeline is
        # now DEPLOYED.
        pipeline_after_deploy = deploy_env.repo.get(TENANT, pipeline_id)
        assert pipeline_after_deploy.status.value == "deployed"
        assert pipeline_after_deploy.resource_manifest is not None
        deployed_manifest = dict(pipeline_after_deploy.resource_manifest)
        deployed_sfn_arn = pipeline_after_deploy.state_machine_arn
        deployed_lambda_arns = dict(pipeline_after_deploy.lambda_arns)
        original_graph_hash = deployed_manifest["graph_hash"]
        original_config_hashes = {
            k: v["config_hash"] for k, v in deployed_manifest["lambdas"].items()
        }
        assert deployed_sfn_arn
        assert len(deployed_lambda_arns) == 1  # one non-trigger node

        # AWS-level sanity checks: the SFN and Lambda really exist.
        sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
        sfn_client.describe_state_machine(stateMachineArn=deployed_sfn_arn)
        lambda_client = boto3.client("lambda", region_name="us-east-1")
        for arn in deployed_lambda_arns.values():
            lambda_client.get_function(FunctionName=arn)

        # -----------------------------------------------------------------
        # Test execution (reuses deployed Lambdas, ephemeral SFN)
        # -----------------------------------------------------------------
        test_event = _make_event(
            "POST",
            f"/pipelines/{pipeline_id}/test",
            body={"test_payload": {"foo": "bar", "correlation_id": "corr-abc123"}},
        )
        test_result = _resolve(app, test_event)
        assert test_result["statusCode"] in (200, 202), test_result

        # The test action created an ephemeral SFN (≠ the deployed one)
        # AND left the deployed manifest untouched.
        pipeline_after_test = deploy_env.repo.get(TENANT, pipeline_id)
        assert pipeline_after_test.status.value == "deployed"
        assert pipeline_after_test.state_machine_arn == deployed_sfn_arn
        assert pipeline_after_test.lambda_arns == deployed_lambda_arns
        assert pipeline_after_test.resource_manifest == deployed_manifest

        # A new SFN was created in addition to the deployed one.
        state_machines = sfn_client.list_state_machines().get("stateMachines", [])
        assert len(state_machines) >= 2, (
            f"Expected deployed SFN + ephemeral test SFN, got {len(state_machines)}"
        )
        ephemeral_sfn = next(
            sm for sm in state_machines if sm["stateMachineArn"] != deployed_sfn_arn
        )
        assert "test" in ephemeral_sfn["name"], (
            f"Ephemeral SFN name must contain 'test' for cleanup: {ephemeral_sfn['name']}"
        )

        # -----------------------------------------------------------------
        # Redeploy with a config change on one node
        # -----------------------------------------------------------------
        # Rotate the token on the pipeline row to simulate the API's
        # redeploy conditional update. In the real flow the redeploy
        # route does this atomically — here we emulate it by updating
        # the configuration first, then invoking the redeploy route.
        # Patch the pipeline row's configuration directly so the Deploy
        # Lambda sees the new config on its next run.
        from domain.models import (  # noqa: PLC0415
            EdgeConfig,
            ExecutionPattern,
            NodeCategory,
            NodeConfig,
            PipelineConfiguration,
            PipelineSettings,
        )

        new_nodes = [
            NodeConfig(
                instance_id="n_trigger01",
                node_type="manual-trigger",
                alias="manual",
                category=NodeCategory.TRIGGER,
                execution_pattern=ExecutionPattern.LAMBDA,
                configuration={
                    "trigger_type": "eventbridge",
                    "event_pattern": {"source": ["media-lake.test"]},
                },
            ),
            NodeConfig(
                instance_id="n_send0001",
                node_type="send-email",
                alias="send_email",
                category=NodeCategory.MEDIA_PROCESSING,
                execution_pattern=ExecutionPattern.LAMBDA,
                configuration={"subject": "v2-changed"},  # CHANGED
            ),
        ]
        new_edges = [
            EdgeConfig(
                id="e_001",
                source="n_trigger01",
                source_handle="out",
                target="n_send0001",
                target_handle="in",
                data_type="any",
            )
        ]
        new_config = PipelineConfiguration(
            nodes=new_nodes, edges=new_edges, settings=PipelineSettings()
        )
        # Patch the pipeline row's configuration via a full replacement
        # using ``repo.update``. The redeploy route will then see the
        # updated configuration when it re-fetches the row, and the
        # Deploy Lambda's diff engine will detect the config change.
        pipeline_updated = deploy_env.repo.get(TENANT, pipeline_id)
        pipeline_updated.configuration = new_config
        deploy_env.repo.update(TENANT, pipeline_updated)

        redeploy_event = _make_event("POST", f"/pipelines/{pipeline_id}/deploy", body={})
        redeploy_result = _resolve(app, redeploy_event)
        assert redeploy_result["statusCode"] in (200, 202), redeploy_result

        pipeline_after_redeploy = deploy_env.repo.get(TENANT, pipeline_id)
        assert pipeline_after_redeploy.status.value == "deployed"
        assert pipeline_after_redeploy.resource_manifest is not None
        redeployed_manifest = dict(pipeline_after_redeploy.resource_manifest)

        # graph_hash unchanged (same topology), config_hash changed.
        assert redeployed_manifest["graph_hash"] == original_graph_hash, (
            "graph_hash must be stable when only config changes"
        )
        new_config_hashes = {k: v["config_hash"] for k, v in redeployed_manifest["lambdas"].items()}
        assert new_config_hashes != original_config_hashes, (
            "config_hash must change when node configuration changes"
        )
        # Exactly one config_hash diverged.
        diverged = {k for k, v in new_config_hashes.items() if v != original_config_hashes.get(k)}
        assert diverged == {"n_send0001"}, (
            f"Expected only n_send0001 to have a new config_hash, got {diverged}"
        )
        # The version_token has been rotated away from the initial one.
        assert pipeline_after_redeploy.version_token != initial_version_token

        # -----------------------------------------------------------------
        # Delete / undeploy
        # -----------------------------------------------------------------
        delete_event = _make_event("DELETE", f"/pipelines/{pipeline_id}")
        delete_result = _resolve(app, delete_event)
        assert delete_result["statusCode"] in (200, 202, 204), delete_result

        pipeline_after_delete = deploy_env.repo.get(TENANT, pipeline_id)
        assert pipeline_after_delete is None or pipeline_after_delete.status.value in {
            "deleted",
            "deleting",
        }

        # If the pipeline row is still present (soft-delete / audit
        # retention), its manifest must be cleared.
        if pipeline_after_delete is not None:
            assert pipeline_after_delete.resource_manifest is None
            assert pipeline_after_delete.state_machine_arn is None
            assert pipeline_after_delete.lambda_arns == {}

        # -----------------------------------------------------------------
        # Assert no orphaned AWS resources remain
        # -----------------------------------------------------------------
        # Every Lambda that was ever part of the pipeline (deployed + any
        # created during redeploy) must be gone.
        for arn in deployed_lambda_arns.values():
            with pytest.raises(ClientError) as exc_info:
                lambda_client.get_function(FunctionName=arn)
            assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"
        for arn in pipeline_after_redeploy.lambda_arns.values():
            with pytest.raises(ClientError) as exc_info:
                lambda_client.get_function(FunctionName=arn)
            assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"

        # The deployed SFN is gone.
        with pytest.raises(ClientError) as exc_info:
            sfn_client.describe_state_machine(stateMachineArn=deployed_sfn_arn)
        assert exc_info.value.response["Error"]["Code"] in {
            "StateMachineDoesNotExist",
            "ResourceNotFoundException",
        }

        # -----------------------------------------------------------------
        # Assert EventBridge publish cadence
        # -----------------------------------------------------------------
        detail_types = [
            entry["DetailType"] for kw in recorded_events for entry in kw.get("Entries", [])
        ]
        # At least two PipelineDeployed (initial + redeploy) and one
        # PipelineDeleted must have been published.
        assert detail_types.count("PipelineDeployed") >= 2, (
            f"Expected ≥2 PipelineDeployed events, got {detail_types}"
        )
        assert detail_types.count("PipelineDeleted") >= 1, (
            f"Expected ≥1 PipelineDeleted event, got {detail_types}"
        )

        # -----------------------------------------------------------------
        # API-level invocation cadence
        # -----------------------------------------------------------------
        invoked_actions = [inv["payload"].get("action") for inv in captured_invocations]
        # Deploy + test + redeploy + undeploy = at least four actions.
        assert invoked_actions.count("deploy") >= 2  # initial + redeploy
        assert invoked_actions.count("test") >= 1
        assert invoked_actions.count("undeploy") >= 1

        # The test invocation payload carries the correlation_id.
        test_payloads = [
            inv["payload"] for inv in captured_invocations if inv["payload"].get("action") == "test"
        ]
        assert test_payloads, "No test action invocation recorded"
        assert test_payloads[0]["test_payload"]["correlation_id"] == "corr-abc123"
