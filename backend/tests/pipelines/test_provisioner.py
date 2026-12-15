"""Unit tests for PipelineProvisioner."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
)
from infra.provisioner import (
    DEPLOY_001,
    DEPLOY_002,
    CrossTenantDeploymentError,
    MissingArtifactError,
    PipelineProvisioner,
    PipelineRoleScopeError,
    ProvisionedResources,
    _parse_s3_uri,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_client_error(code: str, message: str = "error") -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": message}},
        "TestOperation",
    )


def _make_node(
    instance_id: str = "n_abc12345",
    node_type: str = "transcode-video",
    alias: str = "transcode_video",
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    configuration: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        configuration=configuration or {},
    )


def _make_trigger_node(
    instance_id: str = "n_trig0001",
    node_type: str = "eventbridge-trigger",
    alias: str = "eb_trigger",
    event_pattern: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.TRIGGER,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={
            "trigger_type": "eventbridge",
            "event_pattern": event_pattern or {"source": ["media-lake.assets"]},
        },
    )


def _make_provisioner(**overrides) -> PipelineProvisioner:
    defaults = {
        "region": "us-east-1",
        "account_id": "123456789012",
        "sfn_client": MagicMock(),
        "lambda_client": MagicMock(),
        "iam_client": MagicMock(),
        "sqs_client": MagicMock(),
        "events_client": MagicMock(),
        "s3_client": MagicMock(),
        # Injected even where retention is off (the default) so a regression that
        # starts calling CloudWatch Logs is caught by the mock rather than by a
        # real API call from a unit test.
        "logs_client": MagicMock(),
        "permissions_boundary_arn": "arn:aws:iam::123456789012:policy/boundary",
        "resource_prefix": "mlake",
        "environment": "dev",
    }
    defaults.update(overrides)
    provisioner = PipelineProvisioner(**defaults)
    # Create_node_lambda publishes a Lambda version; give the mock
    # lambda client a sane default so tests that don't override it still get a
    # qualified ARN back rather than a bare MagicMock.
    if isinstance(provisioner._lambda, MagicMock):
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:node-fn:1",
            "Version": "1",
        }
    if isinstance(provisioner._events, MagicMock):
        # _create_eventbridge_rule lists existing targets before (re)attaching so
        # redeploys stay idempotent. Default to "no existing targets" so tests
        # that don't exercise replacement still hit the happy path.
        provisioner._events.list_targets_by_rule.return_value = {"Targets": []}
    return provisioner


class TestStepFailureDlq:
    """The per-pipeline, self-contained step-failure DLQ."""

    def test_ensure_creates_named_queue_and_returns_url_arn(self):
        p = _make_provisioner(resource_prefix="mlake", environment="dev")
        p.set_pipeline_name("My Pipeline")
        p._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/x-step-dlq"}
        p._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:x-step-dlq"}
        }
        url, arn = p.ensure_step_failure_dlq("pl-123")
        assert url == "https://sqs/x-step-dlq"
        assert arn.endswith("x-step-dlq")
        # The queue name is the per-pipeline step-dlq name, and it's tagged into
        # the observability read path (dlq tags) — depth is monitored per pipeline.
        create_kwargs = p._sqs.create_queue.call_args.kwargs
        assert create_kwargs["QueueName"].endswith("-step-dlq")
        assert create_kwargs.get("tags")  # discovery/dlq tags present

    def test_ensure_wires_the_redrive_consumer_with_partial_batch_reporting(self):
        """The redrive worker returns batchItemFailures for a message still cooling down.

        Without ReportBatchItemFailures Lambda ignores that list and deletes the whole
        batch, so an auto_redrive message never reached its redrive (test deployment, after D-3).
        """
        p = _make_provisioner(resource_prefix="mlake", environment="dev")
        p.set_pipeline_name("My Pipeline")
        p._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/x-step-dlq"}
        p._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:x-step-dlq"}
        }
        p._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        p._lambda.create_event_source_mapping.return_value = {"UUID": "u-1"}
        p.ensure_step_failure_dlq("pl-123", redrive_function_arn="arn:aws:lambda:x:1:function:r")
        (call,) = p._lambda.create_event_source_mapping.call_args_list
        assert call.kwargs["FunctionName"] == "arn:aws:lambda:x:1:function:r"
        assert call.kwargs["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_ensure_aligns_an_existing_redrive_mapping(self):
        """A mapping created before the fix gains partial-batch reporting on redeploy."""
        p = _make_provisioner(resource_prefix="mlake", environment="dev")
        p.set_pipeline_name("My Pipeline")
        p._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/x-step-dlq"}
        p._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:x-step-dlq"}
        }
        p._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {"UUID": "u-old", "State": "Enabled", "FunctionResponseTypes": []}
            ]
        }
        p.ensure_step_failure_dlq("pl-123", redrive_function_arn="arn:aws:lambda:x:1:function:r")
        p._lambda.update_event_source_mapping.assert_any_call(
            UUID="u-old", FunctionResponseTypes=["ReportBatchItemFailures"]
        )

    def test_step_dlq_name_is_distinct_from_trigger_dlq(self):
        p = _make_provisioner()
        p.set_pipeline_name("P")
        assert p._pipeline_step_dlq_name("pl-1") != p._pipeline_dlq_name("pl-1")
        assert p._pipeline_step_dlq_name("pl-1").endswith("-step-dlq")


# ---------------------------------------------------------------------------
# S3 URI parsing
# ---------------------------------------------------------------------------


class TestParseS3Uri:
    def test_valid_uri(self):
        bucket, key = _parse_s3_uri("s3://my-bucket/path/to/package.zip")
        assert bucket == "my-bucket"
        assert key == "path/to/package.zip"

    def test_invalid_scheme(self):
        with pytest.raises(ValueError, match="Invalid S3 URI"):
            _parse_s3_uri("https://my-bucket/key")


# ---------------------------------------------------------------------------
# Cross-tenant deployment guard
# ---------------------------------------------------------------------------


class TestCrossTenantGuard:
    def test_matching_tenants_succeeds(self):
        provisioner = _make_provisioner()
        # Setup mocks for a minimal provision
        provisioner._s3.head_object.return_value = {}
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:test"
        }

        config = PipelineConfiguration(
            nodes=[_make_node()],
            edges=[],
        )
        node_packages = {"transcode-video": "s3://nodes-bucket/transcode-video/package.zip"}

        # Should not raise
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test"
        }
        result = provisioner.provision_pipeline(
            pipeline_id="pipe-001",
            tenant_id="tenant-A",
            caller_tenant_id="tenant-A",
            configuration=config,
            event_bus_name="mlake-dev-events",
            node_packages=node_packages,
        )
        assert result.sfn_arn != ""

    def test_mismatched_tenants_raises_deploy_001(self):
        provisioner = _make_provisioner()

        config = PipelineConfiguration(nodes=[], edges=[])

        with pytest.raises(CrossTenantDeploymentError) as exc_info:
            provisioner.provision_pipeline(
                pipeline_id="pipe-001",
                tenant_id="tenant-A",
                caller_tenant_id="tenant-B",
                configuration=config,
                event_bus_name="mlake-dev-events",
                node_packages={},
            )

        assert exc_info.value.code == DEPLOY_001
        assert "tenant-B" in exc_info.value.message
        assert "tenant-A" in exc_info.value.message

    def test_deploy_001_error_code(self):
        err = CrossTenantDeploymentError("caller-t", "pipeline-t")
        assert err.code == "DEPLOY_001"


# ---------------------------------------------------------------------------
# S3 artifact pre-flight
# ---------------------------------------------------------------------------


class TestS3ArtifactPreFlight:
    def test_all_artifacts_exist(self):
        provisioner = _make_provisioner()
        provisioner._s3.head_object.return_value = {}

        # Should not raise
        provisioner._validate_artifact_uris(
            {
                "transcode-video": "s3://nodes/transcode-video/package.zip",
                "extract-metadata": "s3://nodes/extract-metadata/package.zip",
            }
        )

        assert provisioner._s3.head_object.call_count == 2

    def test_missing_artifact_raises_deploy_002(self):
        provisioner = _make_provisioner()
        provisioner._s3.head_object.side_effect = _make_client_error("404")

        with pytest.raises(MissingArtifactError) as exc_info:
            provisioner._validate_artifact_uris(
                {
                    "transcode-video": "s3://nodes/transcode-video/package.zip",
                }
            )

        assert exc_info.value.code == DEPLOY_002
        assert "transcode-video" in exc_info.value.message

    def test_access_denied_raises_deploy_002(self):
        provisioner = _make_provisioner()
        provisioner._s3.head_object.side_effect = _make_client_error("403")

        with pytest.raises(MissingArtifactError) as exc_info:
            provisioner._validate_artifact_uris(
                {
                    "my-node": "s3://bucket/key.zip",
                }
            )

        assert exc_info.value.code == DEPLOY_002
        assert "access denied" in exc_info.value.message

    def test_invalid_s3_uri_raises_deploy_002(self):
        provisioner = _make_provisioner()

        with pytest.raises(MissingArtifactError) as exc_info:
            provisioner._validate_artifact_uris(
                {
                    "bad-node": "https://not-s3/key.zip",
                }
            )

        assert exc_info.value.code == DEPLOY_002

    def test_preflight_runs_before_any_resource_creation(self):
        """S3 pre-flight must run before any Lambda/SFN/IAM creation."""
        provisioner = _make_provisioner()
        provisioner._s3.head_object.side_effect = _make_client_error("404")

        config = PipelineConfiguration(
            nodes=[_make_node()],
            edges=[],
        )

        with pytest.raises(MissingArtifactError):
            provisioner.provision_pipeline(
                pipeline_id="pipe-001",
                tenant_id="t1",
                caller_tenant_id="t1",
                configuration=config,
                event_bus_name="bus",
                node_packages={"transcode-video": "s3://b/k.zip"},
            )

        # No AWS resources should have been created
        provisioner._iam.create_role.assert_not_called()
        provisioner._lambda.create_function.assert_not_called()
        provisioner._sfn.create_state_machine.assert_not_called()


# ---------------------------------------------------------------------------
# create_node_lambda
# ---------------------------------------------------------------------------


class TestCreateNodeLambda:
    def test_creates_lambda_with_correct_params(self):
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn"
        }
        # Create_node_lambda publishes a version and returns the
        # qualified ARN (…:function:{name}:{version}), not the $LATEST ARN.
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1",
            "Version": "1",
        }

        node = _make_node(alias="transcode_video")
        arn = provisioner.create_node_lambda(
            pipeline_id="pipe-001",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/transcode-video/package.zip",
        )

        assert arn == "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1"
        provisioner._lambda.publish_version.assert_called_once()
        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert call_kwargs["FunctionName"] == "mlake-dev-pipe-0ff3fcf3b549-transcode_video"
        assert call_kwargs["Code"]["S3Bucket"] == "nodes-bucket"
        assert call_kwargs["Code"]["S3Key"] == "transcode-video/package.zip"
        assert call_kwargs["Environment"]["Variables"]["PIPELINE_ID"] == "pipe-001"
        assert call_kwargs["Environment"]["Variables"]["NODE_ALIAS"] == "transcode_video"

    def test_python_node_defaults_handler_and_arm64(self):
        """Backward compatibility: python zip node -> handler.handler + arm64."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1",
            "Version": "1",
        }
        node = _make_node(alias="py_node")
        provisioner.create_node_lambda(
            "pipe-001", node, "role-arn", "s3://b/k.zip", runtime="python3.13"
        )
        kw = provisioner._lambda.create_function.call_args[1]
        assert kw["Handler"] == "handler.handler"
        assert kw["Runtime"] == "python3.13"
        assert kw["Architectures"] == ["arm64"]

    def test_rust_provided_runtime_uses_bootstrap_handler(self):
        """A provided.al2023 (Rust/Go) node -> Handler 'bootstrap'."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1",
            "Version": "1",
        }
        node = _make_node(alias="rust_node")
        provisioner.create_node_lambda(
            "pipe-001", node, "role-arn", "s3://b/k.zip", runtime="provided.al2023"
        )
        kw = provisioner._lambda.create_function.call_args[1]
        assert kw["Handler"] == "bootstrap"
        assert kw["Runtime"] == "provided.al2023"

    def test_x86_64_architecture_is_honored(self):
        """architecture='x86_64' -> Architectures=['x86_64']."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1",
            "Version": "1",
        }
        node = _make_node(alias="x86_node")
        provisioner.create_node_lambda(
            "pipe-001",
            node,
            "role-arn",
            "s3://b/k.zip",
            runtime="provided.al2023",
            architecture="x86_64",
        )
        kw = provisioner._lambda.create_function.call_args[1]
        assert kw["Architectures"] == ["x86_64"]

    def test_explicit_handler_override_wins(self):
        """A manifest-supplied handler overrides the runtime default."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:test-fn:1",
            "Version": "1",
        }
        node = _make_node(alias="java_node")
        provisioner.create_node_lambda(
            "pipe-001",
            node,
            "role-arn",
            "s3://b/k.zip",
            runtime="java21",
            handler="com.acme.Custom::run",
        )
        kw = provisioner._lambda.create_function.call_args[1]
        assert kw["Handler"] == "com.acme.Custom::run"
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.update_function_code.return_value = {}
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing:2",
            "Version": "2",
        }

        node = _make_node()
        arn = provisioner.create_node_lambda("pipe-001", node, "role-arn", "s3://b/k.zip")
        # Even on the idempotent conflict path we publish a version and return it.
        assert "existing" in arn
        assert arn.endswith(":2")
        provisioner._lambda.update_function_code.assert_called_once()
        provisioner._lambda.publish_version.assert_called_once()

    def test_recreate_on_conflict_deletes_and_recreates(self):
        """recreate_on_conflict=True: conflict → delete + create, never update.

        Regression guard: on a CREATE route, an existing
        function is an orphan from a failed/rolled-back deploy whose
        managed-key env-var decrypt grant may be bound to a dead RoleId.
        An in-place update does NOT re-mint the grant, so every cold start
        fails with KMSAccessDeniedException ("Lambda was unable to decrypt
        the environment variables"). Only delete + create_function mints a
        fresh grant against the current role.
        """
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = [
            _make_client_error("ResourceConflictException"),
            {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:fresh"},
        ]
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:fresh:1",
            "Version": "1",
        }

        node = _make_node(alias="source_media_info")
        arn = provisioner.create_node_lambda(
            "pipe-001",
            node,
            "role-arn",
            "s3://b/k.zip",
            recreate_on_conflict=True,
        )

        assert arn.endswith(":1")
        provisioner._lambda.delete_function.assert_called_once_with(
            FunctionName="mlake-dev-pipe-0ff3fcf3b549-source_media_info"
        )
        # The orphan must be recreated, not updated — update leaves the
        # stale KMS grant in place.
        provisioner._lambda.update_function_code.assert_not_called()
        provisioner._lambda.update_function_configuration.assert_not_called()
        assert provisioner._lambda.create_function.call_count == 2
        provisioner._lambda.publish_version.assert_called_once()

    def test_recreate_on_conflict_retries_delete_propagation(self, monkeypatch):
        """create_function may briefly conflict right after the delete; retry."""
        monkeypatch.setattr("infra.provisioner.time.sleep", lambda _s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = [
            _make_client_error("ResourceConflictException"),  # initial create
            _make_client_error("ResourceConflictException"),  # delete not settled
            {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:fresh"},
        ]
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:fresh:1",
            "Version": "1",
        }

        node = _make_node()
        arn = provisioner.create_node_lambda(
            "pipe-001", node, "role-arn", "s3://b/k.zip", recreate_on_conflict=True
        )

        assert arn.endswith(":1")
        assert provisioner._lambda.create_function.call_count == 3
        provisioner._lambda.update_function_code.assert_not_called()

    def test_recreate_on_conflict_default_false_keeps_update_path(self):
        """Without the flag the historical conflict → update behavior stands."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.update_function_code.return_value = {}
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing:2",
            "Version": "2",
        }

        node = _make_node()
        provisioner.create_node_lambda("pipe-001", node, "role-arn", "s3://b/k.zip")

        provisioner._lambda.delete_function.assert_not_called()
        provisioner._lambda.update_function_code.assert_called_once()

    def test_nodejs_runtime_is_used(self):
        """create_node_lambda with runtime='nodejs24.x' must pass that runtime to create_function."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:js-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:js-fn:1",
            "Version": "1",
        }

        node = _make_node(alias="js_node", node_type="nodejs-processor")
        arn = provisioner.create_node_lambda(
            pipeline_id="pipe-002",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/nodejs-processor/package.zip",
            runtime="nodejs24.x",
        )

        assert "js-fn" in arn
        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert call_kwargs["Runtime"] == "nodejs24.x"

    def test_layer_arns_are_attached(self):
        """create_node_lambda with layer_arns must include Layers in create_function call."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:layered-fn"
        }

        node = _make_node(alias="layered_node")
        provisioner.create_node_lambda(
            pipeline_id="pipe-003",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/layer-test/package.zip",
            layer_arns=["arn:aws:lambda:us-east-1:123456789012:layer:js-middleware:1"],
        )

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert call_kwargs["Layers"] == [
            "arn:aws:lambda:us-east-1:123456789012:layer:js-middleware:1"
        ]

    def test_no_layers_key_when_layer_arns_empty(self):
        """create_node_lambda with no layer_arns must NOT include Layers in create_function call."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:no-layers-fn"
        }

        node = _make_node(alias="no_layers_node")
        provisioner.create_node_lambda(
            pipeline_id="pipe-004",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/no-layers/package.zip",
        )

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert "Layers" not in call_kwargs

    def test_extra_env_is_merged_into_environment(self):
        """create_node_lambda with extra_env merges service env into Lambda environment."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:env-fn"
        }

        node = _make_node(alias="env_node", instance_id="n_env00001")
        provisioner.create_node_lambda(
            pipeline_id="pipe-005",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/env-test/package.zip",
            extra_env={"ASSET_SERVICE_URL": "https://api.example.com"},
        )

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        env_vars = call_kwargs["Environment"]["Variables"]
        # extra_env key must be present
        assert env_vars["ASSET_SERVICE_URL"] == "https://api.example.com"
        # identity keys must still be present
        assert env_vars["PIPELINE_ID"] == "pipe-005"
        assert env_vars["NODE_INSTANCE_ID"] == "n_env00001"
        assert env_vars["NODE_ALIAS"] == "env_node"

    def test_identity_keys_win_over_extra_env(self):
        """Identity keys (PIPELINE_ID etc.) must not be overridden by extra_env."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:identity-fn"
        }

        node = _make_node(alias="id_node", instance_id="n_id000001")
        provisioner.create_node_lambda(
            pipeline_id="pipe-006",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/identity/package.zip",
            extra_env={"PIPELINE_ID": "INJECTED_SHOULD_NOT_WIN"},
        )

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        env_vars = call_kwargs["Environment"]["Variables"]
        # identity key must be the real value, not the injected one
        assert env_vars["PIPELINE_ID"] == "pipe-006"

    def test_nodejs_runtime_and_js_layer_with_extra_env(self):
        """Full composite: nodejs runtime + JS layer ARN + extra_env all applied correctly."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:full-fn"
        }

        node = _make_node(alias="full_node", node_type="video-transcode", instance_id="n_full0001")
        provisioner.create_node_lambda(
            pipeline_id="pipe-007",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/video-transcode/package.zip",
            runtime="nodejs24.x",
            layer_arns=["arn:aws:lambda:us-east-1:123456789012:layer:node-middleware:5"],
            extra_env={"ASSET_SERVICE_URL": "https://api", "CONTENT_BUCKET": "my-bucket"},
        )

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert call_kwargs["Runtime"] == "nodejs24.x"
        assert call_kwargs["Layers"] == [
            "arn:aws:lambda:us-east-1:123456789012:layer:node-middleware:5"
        ]
        env_vars = call_kwargs["Environment"]["Variables"]
        assert env_vars["ASSET_SERVICE_URL"] == "https://api"
        assert env_vars["CONTENT_BUCKET"] == "my-bucket"
        assert env_vars["PIPELINE_ID"] == "pipe-007"
        assert env_vars["NODE_TYPE"] == "video-transcode"

    def test_idempotent_conflict_applies_runtime_layers_env(self):
        """On ResourceConflictException, update_function_configuration must set runtime/layers/env."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.update_function_code.return_value = {}
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:conflict-fn"
            }
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:conflict-fn:3",
            "Version": "3",
        }

        node = _make_node(alias="conflict_node", instance_id="n_conf0001")
        arn = provisioner.create_node_lambda(
            pipeline_id="pipe-008",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://b/k.zip",
            runtime="nodejs24.x",
            layer_arns=["arn:layer:js:1"],
            extra_env={"ASSET_SERVICE_URL": "https://api"},
        )

        assert "conflict-fn" in arn
        update_cfg_kwargs = provisioner._lambda.update_function_configuration.call_args[1]
        assert update_cfg_kwargs["Runtime"] == "nodejs24.x"
        assert update_cfg_kwargs["Layers"] == ["arn:layer:js:1"]
        env_vars = update_cfg_kwargs["Environment"]["Variables"]
        assert env_vars["ASSET_SERVICE_URL"] == "https://api"
        assert env_vars["PIPELINE_ID"] == "pipe-008"
        # The code update must settle before the config update, else Lambda
        # raises ResourceConflictException on the second call.
        provisioner._lambda.get_waiter.assert_called_with("function_updated_v2")
        # The function must settle before the code update (another tier-2 thread
        # may be pushing its environment), before the config update, and before
        # the version publish, so the waiter is used three times on
        # the conflict path.
        assert provisioner._lambda.get_waiter.return_value.wait.call_count == 3

    def test_create_conflict_waits_out_an_in_flight_update_before_the_code_update(self):
        """The code update absorbs a conflict with the config thread instead of failing."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.update_function_code.side_effect = [
            _make_client_error("ResourceConflictException"),
            {},
        ]
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:conflict-fn"
            }
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:conflict-fn:3",
            "Version": "3",
        }

        provisioner.create_node_lambda(
            pipeline_id="pipe-008",
            node=_make_node(alias="conflict_node", instance_id="n_conf0001"),
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://b/k.zip",
            runtime="nodejs24.x",
        )

        assert provisioner._lambda.update_function_code.call_count == 2
        provisioner._lambda.update_function_configuration.assert_called_once()


# ---------------------------------------------------------------------------
# Node log-group retention
# ---------------------------------------------------------------------------


class TestNodeLogRetention:
    """Retention has to be APPLIED, not just reported.

    Lambda creates ``/aws/lambda/{fn}`` implicitly with no retention policy, so
    without these calls the step-logs API would report a retention window that
    nothing in the account had actually configured.
    """

    def _publishable(self, provisioner: PipelineProvisioner) -> None:
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:fn:1",
            "Version": "1",
        }

    def test_retention_is_applied_to_the_node_log_group(self):
        provisioner = _make_provisioner(step_log_retention_days=90)
        self._publishable(provisioner)

        provisioner.create_node_lambda(
            pipeline_id="pipe-001",
            node=_make_node(alias="transcode_video"),
            role_arn="arn:aws:iam::123456789012:role/test-role",
            s3_package_uri="s3://nodes-bucket/pkg.zip",
        )

        expected_group = "/aws/lambda/mlake-dev-pipe-0ff3fcf3b549-transcode_video"
        provisioner._logs.create_log_group.assert_called_once_with(logGroupName=expected_group)
        provisioner._logs.put_retention_policy.assert_called_once_with(
            logGroupName=expected_group, retentionInDays=90
        )

    def test_zero_retention_touches_cloudwatch_not_at_all(self):
        """0 means "leave it at never expire" — not "set retention to 0"."""
        provisioner = _make_provisioner(step_log_retention_days=0)
        self._publishable(provisioner)

        provisioner.create_node_lambda(
            pipeline_id="pipe-001",
            node=_make_node(),
            role_arn="role-arn",
            s3_package_uri="s3://b/k.zip",
        )

        provisioner._logs.create_log_group.assert_not_called()
        provisioner._logs.put_retention_policy.assert_not_called()

    def test_existing_log_group_still_gets_the_policy(self):
        """A redeploy hits ResourceAlreadyExists — retention must still be set."""
        provisioner = _make_provisioner(step_log_retention_days=30)
        provisioner._logs.create_log_group.side_effect = _make_client_error(
            "ResourceAlreadyExistsException"
        )

        provisioner.apply_log_retention("mlake-dev-pipe-abc-node")

        provisioner._logs.put_retention_policy.assert_called_once_with(
            logGroupName="/aws/lambda/mlake-dev-pipe-abc-node", retentionInDays=30
        )

    def test_create_failure_skips_retention_without_raising(self):
        """Retention is operational, not correctness — a deploy must not fail."""
        provisioner = _make_provisioner(step_log_retention_days=30)
        provisioner._logs.create_log_group.side_effect = _make_client_error("AccessDeniedException")

        provisioner.apply_log_retention("mlake-dev-pipe-abc-node")

        provisioner._logs.put_retention_policy.assert_not_called()

    def test_put_retention_failure_is_swallowed(self):
        provisioner = _make_provisioner(step_log_retention_days=30)
        provisioner._logs.put_retention_policy.side_effect = _make_client_error(
            "ThrottlingException"
        )

        # Must not raise — the pipeline is still fully functional without it.
        provisioner.apply_log_retention("mlake-dev-pipe-abc-node")

    def test_trigger_lambda_log_group_gets_retention_too(self):
        """The trigger Lambda writes the entry node's input and runs middleware."""
        provisioner = _make_provisioner(step_log_retention_days=14)
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:trig"
        }

        provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-pipe-001-trigger",
            role_arn="role-arn",
            code_bucket="b",
            code_key="k.zip",
            layer_arns=[],
            environment={},
            pipeline_id="pipe-001",
        )

        provisioner._logs.put_retention_policy.assert_called_once_with(
            logGroupName="/aws/lambda/mlake-dev-pipe-pipe-001-trigger",
            retentionInDays=14,
        )

    def test_negative_retention_is_clamped_to_off(self):
        provisioner = _make_provisioner(step_log_retention_days=-7)
        provisioner.apply_log_retention("mlake-dev-pipe-abc-node")
        provisioner._logs.create_log_group.assert_not_called()


# ---------------------------------------------------------------------------
# create_sfn_state_machine
# ---------------------------------------------------------------------------


class TestCreateSfnStateMachine:
    def test_creates_state_machine(self):
        provisioner = _make_provisioner()
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:test-sfn"
        }

        asl = {"StartAt": "Start", "States": {"Start": {"Type": "Pass", "End": True}}}
        arn = provisioner.create_sfn_state_machine("pipe-001", asl, "role-arn")

        assert "test-sfn" in arn
        call_kwargs = provisioner._sfn.create_state_machine.call_args[1]
        assert call_kwargs["name"] == "mlake-dev-pipeline-0ff3fcf3b549"
        assert json.loads(call_kwargs["definition"]) == asl

    def test_idempotent_on_already_exists(self):
        provisioner = _make_provisioner()
        provisioner._sfn.create_state_machine.side_effect = _make_client_error(
            "StateMachineAlreadyExists"
        )
        provisioner._sfn.update_state_machine.return_value = {}

        arn = provisioner.create_sfn_state_machine(
            "pipe-001",
            {"StartAt": "S", "States": {"S": {"Type": "Pass", "End": True}}},
            "role-arn",
        )
        assert "mlake-dev-pipeline-0ff3fcf3b549" in arn
        provisioner._sfn.update_state_machine.assert_called_once()


# ---------------------------------------------------------------------------
# create_iam_role
# ---------------------------------------------------------------------------


class TestCreateIamRole:
    def test_creates_role_with_permissions_boundary(self):
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }

        arn = provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)

        assert "test-role" in arn
        call_kwargs = provisioner._iam.create_role.call_args[1]
        assert call_kwargs["PermissionsBoundary"] == "arn:aws:iam::123456789012:policy/boundary"
        trust = json.loads(call_kwargs["AssumeRolePolicyDocument"])
        services = trust["Statement"][0]["Principal"]["Service"]
        assert "lambda.amazonaws.com" in services
        assert "states.amazonaws.com" in services

    def test_idempotent_on_already_exists(self):
        provisioner = _make_provisioner()
        provisioner._iam.create_role.side_effect = _make_client_error("EntityAlreadyExists")
        provisioner._iam.get_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/existing"}
        }

        arn = provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        assert "existing" in arn

    def test_no_permissions_boundary_when_not_set(self):
        provisioner = _make_provisioner(permissions_boundary_arn=None)
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test"}
        }

        provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        call_kwargs = provisioner._iam.create_role.call_args[1]
        assert "PermissionsBoundary" not in call_kwargs


class TestExistingRolesGetTheBoundaryFirst:
    """IAM lets the provisioner write a policy onto a pipeline role only when the role
    already carries the pipeline boundary, so an existing
    node role AND an existing trigger role — two different roles — get it before any
    policy call."""

    _TABLES = {
        "executions_table": "mlake-dev-pipeline-executions",
        "pipelines_table": "mlake-dev-pipelines",
        "trigger_state_table": "mlake-dev-pipeline-trigger-state",
    }
    BOUNDARY = "arn:aws:iam::123456789012:policy/boundary"

    @staticmethod
    def _existing(**overrides) -> PipelineProvisioner:
        provisioner = _make_provisioner(**overrides)
        provisioner._iam.create_role.side_effect = _make_client_error("EntityAlreadyExists")
        provisioner._iam.get_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/existing"}
        }
        return provisioner

    @staticmethod
    def _order(provisioner) -> list[str]:
        return [c[0] for c in provisioner._iam.method_calls]

    def _assert_boundary_first(self, provisioner, role_name):
        names = self._order(provisioner)
        first = names.index("put_role_permissions_boundary")
        for later in ("update_assume_role_policy", "attach_role_policy", "put_role_policy"):
            if later in names:
                assert first < names.index(later), (later, names)
        provisioner._iam.put_role_permissions_boundary.assert_any_call(
            RoleName=role_name, PermissionsBoundary=self.BOUNDARY
        )

    def test_an_existing_node_role(self):
        provisioner = self._existing()
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        self._assert_boundary_first(provisioner, provisioner._pipeline_role_name("pipe-001"))

    def test_an_existing_trigger_role(self):
        provisioner = self._existing()
        provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        self._assert_boundary_first(provisioner, provisioner.tenant_trigger_role_name("t-1"))

    def test_a_secrets_grant_on_a_no_op_redeploy(self):
        provisioner = _make_provisioner()
        policy = {"Version": "2012-10-17", "Statement": []}
        provisioner.apply_integration_secrets_policy("pipe-001", tenant_id="t-1", policy=policy)
        self._assert_boundary_first(provisioner, provisioner._pipeline_role_name("pipe-001"))

    def test_no_boundary_call_without_a_configured_boundary(self):
        provisioner = self._existing(permissions_boundary_arn=None)
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        provisioner._iam.put_role_permissions_boundary.assert_not_called()


class TestSharedTriggerRoleRetriesConcurrentIamChanges:
    """The tenant trigger role is shared by every pipeline of the tenant, so hydration
    deploying several at once collides on it with ConcurrentModificationException."""

    _TABLES = TestExistingRolesGetTheBoundaryFirst._TABLES

    @pytest.fixture
    def sleeps(self, monkeypatch) -> list[float]:
        recorded: list[float] = []
        monkeypatch.setattr("infra.provisioner.time.sleep", recorded.append)
        return recorded

    def test_a_concurrent_tag_role_is_retried_until_it_succeeds(self, sleeps):
        provisioner = TestExistingRolesGetTheBoundaryFirst._existing()
        conflict = _make_client_error("ConcurrentModificationException")
        # Three tries for the service-caller tag, then the identity-tag converge.
        provisioner._iam.tag_role.side_effect = [conflict, conflict, {}, {}]

        arn = provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)

        assert arn == "arn:aws:iam::123456789012:role/existing"
        assert provisioner._iam.tag_role.call_count == 4
        assert len(sleeps) == 2
        # Jittered exponential back-off: base 0.5 s, then 1 s, each scaled by 0.5-1.0.
        assert 0.25 <= sleeps[0] <= 0.5
        assert 0.5 <= sleeps[1] <= 1.0
        provisioner._iam.put_role_policy.assert_called_once()

    def test_a_non_retryable_error_is_raised_at_once(self, sleeps):
        provisioner = TestExistingRolesGetTheBoundaryFirst._existing()
        provisioner._iam.tag_role.side_effect = _make_client_error("AccessDenied")

        with pytest.raises(ClientError, match="AccessDenied"):
            provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)

        assert provisioner._iam.tag_role.call_count == 1
        assert sleeps == []

    def test_a_conflict_on_every_attempt_raises_after_six(self, sleeps):
        provisioner = TestExistingRolesGetTheBoundaryFirst._existing()
        provisioner._iam.tag_role.side_effect = _make_client_error("ConcurrentModification")

        with pytest.raises(ClientError, match="ConcurrentModification"):
            provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)

        assert provisioner._iam.tag_role.call_count == 6
        assert len(sleeps) == 5
        assert all(s <= 8.0 for s in sleeps)

    def test_the_boundary_write_is_retried_too(self, sleeps):
        provisioner = TestExistingRolesGetTheBoundaryFirst._existing()
        provisioner._iam.put_role_permissions_boundary.side_effect = [
            _make_client_error("Throttling"),
            {},
        ]

        provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)

        assert provisioner._iam.put_role_permissions_boundary.call_count == 2
        assert len(sleeps) == 1


# ---------------------------------------------------------------------------
# create_trigger_role (story A1-4)
# ---------------------------------------------------------------------------


class TestCreateTriggerRole:
    """The trigger worker's OWN role — never the node role."""

    _TABLES = {
        "executions_table": "mlake-dev-pipeline-executions",
        "pipelines_table": "mlake-dev-pipelines",
        "trigger_state_table": "mlake-dev-pipeline-trigger-state",
    }

    def _created(self, **overrides):
        provisioner = _make_provisioner(**overrides)
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger"}
        }
        arn = provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        return provisioner, arn

    def test_name_keeps_the_pipe_role_infix_and_trigger_suffix(self):
        """Must match the deploy worker's CreateRole/PassRole grant (…-pipe-role-*)."""
        provisioner, _ = self._created()
        name = provisioner._iam.create_role.call_args.kwargs["RoleName"]
        assert name.startswith("mlake-dev-pipe-role-")
        assert name.endswith("-tenant-trigger")
        assert len(name) <= 64
        assert name != provisioner._pipeline_role_name("pipe-001")

    def test_new_role_may_act_as_pipelines_api(self):
        """service-caller-proof section 9: the trigger calls the platform as pipelines-api."""
        provisioner, _ = self._created()
        tags = {t["Key"]: t["Value"] for t in provisioner._iam.create_role.call_args.kwargs["Tags"]}
        assert tags["MediaLakeServiceCaller"].split() == ["pipelines-api", "pipeline-trigger"]
        assert tags["TenantId"] == "t-1"

    def test_existing_role_is_tagged_on_refresh(self):
        from botocore.exceptions import ClientError

        provisioner = _make_provisioner()
        provisioner._iam.create_role.side_effect = ClientError(
            {"Error": {"Code": "EntityAlreadyExists", "Message": "x"}}, "CreateRole"
        )
        provisioner._iam.get_role.return_value = {"Role": {"Arn": "arn:aws:iam::1:role/r"}}
        provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        # The identity-tag converge writes after it, so look at every tag write.
        written = [t for c in provisioner._iam.tag_role.call_args_list for t in c.kwargs["Tags"]]
        assert {
            "Key": "MediaLakeServiceCaller",
            "Value": "pipelines-api pipeline-trigger",
        } in written

    def test_one_role_per_tenant_not_per_pipeline(self):
        """The policy has no pipeline-specific input, so neither does the name."""
        provisioner = _make_provisioner()
        assert provisioner.tenant_trigger_role_name("t-1") == provisioner.tenant_trigger_role_name(
            "t-1"
        )
        assert provisioner.tenant_trigger_role_name("t-1") != provisioner.tenant_trigger_role_name(
            "t-2"
        )
        provisioner._iam.create_role.return_value = {"Role": {"Arn": "arn:x"}}
        provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        provisioner.create_trigger_role("pipe-002", tenant_id="t-1", **self._TABLES)
        names = {c.kwargs["RoleName"] for c in provisioner._iam.create_role.call_args_list}
        assert names == {provisioner.tenant_trigger_role_name("t-1")}

    def test_tenant_ids_that_share_hex_characters_do_not_collide(self):
        """A pipeline-style hex-tail uid would map both of these to the same name."""
        provisioner = _make_provisioner()
        assert provisioner.tenant_trigger_role_name(
            "acme-0000000000ab"
        ) != provisioner.tenant_trigger_role_name("zeta-0000000000ab")

    def test_shared_and_legacy_roles_are_told_apart(self):
        provisioner = _make_provisioner()
        cls = type(provisioner)
        assert cls.is_tenant_trigger_role(provisioner.tenant_trigger_role_name("t-1"))
        assert cls.is_tenant_trigger_role(
            f"arn:aws:iam::123456789012:role/{provisioner.tenant_trigger_role_name('t-1')}"
        )
        # A per-pipeline name cannot end with the tenant suffix, even for a
        # pipeline literally named "tenant".
        provisioner.set_pipeline_name("tenant")
        assert not cls.is_tenant_trigger_role(provisioner._trigger_role_name("pipe-001"))

    def test_is_tagged_with_its_tenant_not_a_pipeline(self):
        provisioner, _ = self._created()
        tags = {t["Key"]: t["Value"] for t in provisioner._iam.create_role.call_args.kwargs["Tags"]}
        assert tags["TenantId"] == "t-1"
        assert "PipelineId" not in tags

    def test_trusts_lambda_only(self):
        provisioner, _ = self._created()
        trust = json.loads(
            provisioner._iam.create_role.call_args.kwargs["AssumeRolePolicyDocument"]
        )
        assert trust["Statement"][0]["Principal"]["Service"] == ["lambda.amazonaws.com"]

    def test_carries_the_permissions_boundary(self):
        provisioner, _ = self._created()
        boundary = provisioner._iam.create_role.call_args.kwargs["PermissionsBoundary"]
        assert boundary == "arn:aws:iam::123456789012:policy/boundary"

    def test_can_write_its_own_logs(self):
        """Found live: the trigger ran four times, errored zero times and produced no
        log group — the role had no CloudWatch Logs grant, so every condition it
        evaluated was invisible. It carries the same basic-execution policy every
        other Lambda role here does."""
        provisioner, _ = self._created()
        attached = provisioner._iam.attach_role_policy.call_args.kwargs
        assert attached["RoleName"].endswith("-trigger")
        assert attached["PolicyArn"] == (
            "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
        )

    def test_idempotent_refreshes_trust_and_policy(self):
        provisioner = _make_provisioner()
        provisioner._iam.create_role.side_effect = _make_client_error("EntityAlreadyExists")
        provisioner._iam.get_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/existing-trigger"}
        }
        arn = provisioner.create_trigger_role("pipe-001", tenant_id="t-1", **self._TABLES)
        assert "existing-trigger" in arn
        provisioner._iam.update_assume_role_policy.assert_called_once()
        provisioner._iam.put_role_policy.assert_called_once()
        assert (
            provisioner._iam.put_role_policy.call_args.kwargs["PolicyName"]
            == "PipelineTriggerPolicy"
        )

    def test_policy_grants_exactly_the_trigger_bookkeeping(self):
        provisioner, _ = self._created(runtime_data_bucket="mlake-dev-runtime-data")
        sids = _statements_by_sid(_put_role_policy_document(provisioner))

        # Three tables, three grants, each on its own table — never a wildcard.
        # GetItem on executions is the hop guard reading the cause's trigger_depth.
        assert sids["StampExecutionRow"]["Action"] == ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        assert sids["StampExecutionRow"]["Resource"].endswith(
            ":table/mlake-dev-pipeline-executions"
        )
        assert sids["RunGroupGate"]["Resource"].endswith(":table/mlake-dev-pipelines")
        assert sids["TriggerState"]["Resource"][0].endswith(
            ":table/mlake-dev-pipeline-trigger-state"
        )
        # Start + list only; no Stop, no SendTask*, no GetExecutionHistory.
        assert set(sids["StartPipelineExecutions"]["Action"]) == {
            "states:StartExecution",
            "states:ListExecutions",
            "states:DescribeExecution",
        }
        # GET-only API reads for condition evaluation.
        assert sids["ReadAssetState"]["Resource"].endswith(":*/*/GET/*")
        # Tenant-scoped S3 (the same statements the node role gets).
        assert "PlatformTenantObjects" in sids
        assert any("executions/t-1/*" in r for r in sids["PlatformTenantObjects"]["Resource"])
        assert "/agent-runs/" not in json.dumps(sids["PlatformTenantObjects"])

    def test_policy_grants_nothing_a_node_needs(self):
        provisioner, _ = self._created()
        policy = _put_role_policy_document(provisioner)
        actions = {
            a
            for s in policy["Statement"]
            for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        }
        for forbidden in (
            "lambda:InvokeFunction",
            "states:SendTaskSuccess",
            "states:StopExecution",
            "states:GetExecutionHistory",
            "events:PutEvents",
            "sts:AssumeRole",
            "dynamodb:DeleteItem",
        ):
            assert forbidden not in actions, forbidden

    def test_trigger_lambda_update_path_refreshes_role(self):
        """An existing trigger Lambda born with the node role must move to its own."""
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.get_function.return_value = {
            "Configuration": {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"}
        }
        provisioner._wait_for_function_updated = lambda name: None
        provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-x-trigger",
            role_arn="arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger",
            code_bucket="b",
            code_key="k",
            layer_arns=[],
            environment={"A": "1"},
            pipeline_id="pipe-001",
        )
        cfg = provisioner._lambda.update_function_configuration.call_args.kwargs
        assert cfg["Role"] == "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger"
        # The artifact tag is kept truthful on the update path (redeploy-drift reads it).
        tags = provisioner._lambda.tag_resource.call_args.kwargs
        assert tags["Tags"] == {"ArtifactKey": "k"}

    def test_trigger_lambda_create_path_tags_the_artifact_key(self):
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"
        }
        provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-x-trigger",
            role_arn="arn:aws:iam::123456789012:role/r",
            code_bucket="b",
            code_key="pipeline-trigger/v1.0.0/abc.zip",
            layer_arns=[],
            environment={},
            pipeline_id="pipe-001",
        )
        tags = provisioner._lambda.create_function.call_args.kwargs["Tags"]
        assert tags["ArtifactKey"] == "pipeline-trigger/v1.0.0/abc.zip"

    def test_trigger_lambda_create_waits_out_iam_propagation(self, monkeypatch):
        """A role created moments earlier is rejected by CreateFunction with
        'cannot be assumed by Lambda' until IAM propagates. Reproduced on a fresh
        environment: every hydrated pipeline failed here, and because the rollback
        deleted the role, every redeploy hit the same window. Retry, then succeed."""
        import infra.provisioner as prov_module

        sleeps: list[int] = []
        monkeypatch.setattr(prov_module.time, "sleep", lambda s: sleeps.append(s))
        provisioner = _make_provisioner()
        not_yet = _make_client_error(
            "InvalidParameterValueException",
            "The role defined for the function cannot be assumed by Lambda.",
        )
        provisioner._lambda.create_function.side_effect = [
            not_yet,
            not_yet,
            {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"},
        ]
        arn = provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-x-trigger",
            role_arn="arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger",
            code_bucket="b",
            code_key="k",
            layer_arns=[],
            environment={},
            pipeline_id="pipe-001",
        )
        assert arn.endswith(":function:t")
        assert provisioner._lambda.create_function.call_count == 3
        assert len(sleeps) == 2 and all(s > 0 for s in sleeps)

    def test_trigger_lambda_create_waits_out_the_kms_grant_propagation_error(self, monkeypatch):
        """The same IAM window, reported by KMS: Lambda's grant for the function's
        environment variables names a role KMS cannot see yet. Seen live when the
        Default-Document-Pipeline hydration failed on a fresh environment."""
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        not_yet = _make_client_error(
            "InvalidParameterValueException",
            "Lambda was unable to configure access to your environment variables because the "
            "KMS key is invalid for CreateGrant. Please check your KMS key settings. KMS "
            "Exception: InvalidArnException KMS Message: ARN does not refer to a valid principal: "
            "arn:aws:sts::123456789012:assumed-role/mlake-dev-pipe-role-x-trigger/x",
        )
        provisioner._lambda.create_function.side_effect = [
            not_yet,
            {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"},
        ]
        arn = provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-x-trigger",
            role_arn="arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger",
            code_bucket="b",
            code_key="k",
            layer_arns=[],
            environment={"A": "1"},
            pipeline_id="pipe-001",
        )
        assert arn.endswith(":function:t")
        assert provisioner._lambda.create_function.call_count == 2

    def test_trigger_lambda_create_does_not_retry_other_invalid_parameters(self, monkeypatch):
        """Only the propagation message is retried; a genuinely bad parameter is not."""
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "InvalidParameterValueException", "Unzipped size must be smaller than 262144000 bytes"
        )
        with pytest.raises(ClientError):
            provisioner._create_trigger_lambda(
                function_name="mlake-dev-pipe-x-trigger",
                role_arn="arn:aws:iam::123456789012:role/r",
                code_bucket="b",
                code_key="k",
                layer_arns=[],
                environment={},
                pipeline_id="pipe-001",
            )
        assert provisioner._lambda.create_function.call_count == 1

    def test_trigger_lambda_create_gives_up_after_the_window(self, monkeypatch):
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "InvalidParameterValueException",
            "The role defined for the function cannot be assumed by Lambda.",
        )
        with pytest.raises(ClientError):
            provisioner._create_trigger_lambda(
                function_name="mlake-dev-pipe-x-trigger",
                role_arn="arn:aws:iam::123456789012:role/r",
                code_bucket="b",
                code_key="k",
                layer_arns=[],
                environment={},
                pipeline_id="pipe-001",
            )
        assert provisioner._lambda.create_function.call_count == 8

    def test_trigger_lambda_update_waits_out_iam_propagation(self, monkeypatch):
        """The redeploy path: the function exists, so it is REPOINTED at the trigger role
        created a moment ago, and update_function_configuration meets the same window.
        Without the retry such a pipeline could not be redeployed at all, because the
        rollback deleted the new role and every retry recreated it."""
        import infra.provisioner as prov_module

        sleeps: list[int] = []
        monkeypatch.setattr(prov_module.time, "sleep", lambda s: sleeps.append(s))
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException", "Function already exist"
        )
        provisioner._lambda.get_waiter.return_value.wait.return_value = None
        not_yet = _make_client_error(
            "InvalidParameterValueException",
            "The role defined for the function cannot be assumed by Lambda.",
        )
        provisioner._lambda.update_function_configuration.side_effect = [not_yet, not_yet, {}]
        provisioner._lambda.get_function.return_value = {
            "Configuration": {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"}
        }
        role = "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-x-trigger"
        arn = provisioner._create_trigger_lambda(
            function_name="mlake-dev-pipe-x-trigger",
            role_arn=role,
            code_bucket="b",
            code_key="k",
            layer_arns=[],
            environment={"A": "1"},
            pipeline_id="pipe-001",
        )
        assert arn.endswith(":function:t")
        calls = provisioner._lambda.update_function_configuration.call_args_list
        assert len(calls) == 3 and all(c.kwargs["Role"] == role for c in calls)
        assert len(sleeps) == 2

    def test_trigger_lambda_update_does_not_retry_other_invalid_parameters(self, monkeypatch):
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException", "Function already exist"
        )
        provisioner._lambda.update_function_configuration.side_effect = _make_client_error(
            "InvalidParameterValueException", "Layers are not supported on this runtime"
        )
        with pytest.raises(ClientError):
            provisioner._create_trigger_lambda(
                function_name="mlake-dev-pipe-x-trigger",
                role_arn="arn:aws:iam::123456789012:role/r",
                code_bucket="b",
                code_key="k",
                layer_arns=[],
                environment={},
                pipeline_id="pipe-001",
            )
        assert provisioner._lambda.update_function_configuration.call_count == 1


# ---------------------------------------------------------------------------
# Per-pipeline role S3 tenant scoping (at the identity layer)
# ---------------------------------------------------------------------------


def _put_role_policy_document(provisioner: PipelineProvisioner) -> dict:
    """Return the inline policy document passed to put_role_policy."""
    call_kwargs = provisioner._iam.put_role_policy.call_args.kwargs
    return json.loads(call_kwargs["PolicyDocument"])


def _statements_by_sid(policy: dict) -> dict[str, dict]:
    return {stmt["Sid"]: stmt for stmt in policy["Statement"] if "Sid" in stmt}


class TestPipelineRoleDeploymentScoping:
    """Every ARN in the per-pipeline role must be deployment-scoped.

    Multiple Media Lake deployments can share one AWS account (e.g. prefix
    ``ml2`` env ``dev`` alongside prefix ``other`` env ``dev``). Any grant
    that is not scoped to ``{prefix}-{environment}-`` lets one deployment's
    pipelines reach another's resources.
    """

    def _policy(self) -> dict:
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    def test_eventbridge_publish_scoped_to_deployment_buses(self):
        """events:PutEvents must not be Resource:* (cross-deployment bus writes)."""
        sids = _statements_by_sid(self._policy())
        stmt = sids["EventBridgePublish"]
        resources = stmt["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        assert resources != ["*"], (
            "PutEvents on * lets a pipeline write to another deployment's bus"
        )
        for arn in resources:
            # Classic bus, or the EventsV2 bus of the same name (any generated id).
            assert "event-bus/mlake-dev-" in arn or "event-busv2/mlake-dev-" in arn, (
                f"bus ARN must be scoped to the deployment stem. Got: {arn}"
            )
        assert any("event-busv2/mlake-dev-" in arn for arn in resources), (
            "nodes and StepFailureHandled publish to the EventsV2 bus when it is wired"
        )

    def test_node_metrics_grant_is_namespace_scoped(self):
        """The role is also the ECS task role, so it must publish node metrics.

        Container-tier nodes have no Lambda platform to extract EMF from stdout
        (verified live: the ecs_fargate node was absent from MediaLake/Nodes
        while every Lambda node in the same pipeline reported), so the
        middleware falls back to cloudwatch:PutMetricData.

        PutMetricData accepts no resource ARN, so the deployment-scoping rule
        this class enforces cannot apply — the namespace condition is the only
        scope IAM offers, and it must be present.
        """
        stmt = _statements_by_sid(self._policy())["PublishNodeMetrics"]
        assert stmt["Action"] == ["cloudwatch:PutMetricData"]
        assert stmt["Resource"] == "*"
        assert stmt["Condition"]["StringEquals"]["cloudwatch:namespace"] == "MediaLake/Nodes"

    def test_resource_scoped_statements_carry_deployment_stem(self):
        """SQS / SFN / Lambda / DynamoDB grants stay within this deployment."""
        sids = _statements_by_sid(self._policy())
        for sid in ("SQSAccess", "SFNAccess", "InvokeNodeLambdas", "PendingJobsTable"):
            resources = sids[sid]["Resource"]
            resources = resources if isinstance(resources, list) else [resources]
            for arn in resources:
                assert "mlake-dev-" in arn, (
                    f"{sid} ARN is not deployment-scoped; two deployments in one "
                    f"account would share it. Got: {arn}"
                )

    def _policy_with(self, **overrides) -> dict:
        provisioner = _make_provisioner(**overrides)
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", state=None)
        return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    def test_pass_role_names_the_configured_mediaconvert_role(self):
        """With the execution role known, PassRole is on that role alone."""
        role_arn = "arn:aws:iam::123456789012:role/mlake-dev-DataPlane-MediaConvertRole-ABC"
        stmt = _statements_by_sid(self._policy_with(mediaconvert_execution_role_arn=role_arn))[
            "PassMediaConvertRole"
        ]
        assert stmt["Resource"] == role_arn
        assert stmt["Condition"] == {
            "StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}
        }

    def test_pass_role_keeps_the_pattern_when_the_role_is_unknown(self):
        stmt = _statements_by_sid(self._policy())["PassMediaConvertRole"]
        assert stmt["Resource"] == "arn:aws:iam::123456789012:role/*MediaConvert*"


#: A deployment-shaped S3 scope (what PipelinesServiceStack passes the deploy worker).
_TEMPLATE = "arn:aws:s3:::mlake-dev-{name}-1234567-*"
_RDB = "mlake-dev-runtime-data-1234567-us-east-1"
_DERIVED = "mlake-dev-derived-1234567-us-east-1"
_UPLOADS = "mlake-dev-uploads-1234567-us-east-1"
#: The generated statements, checked in so the infra suite can prove they stay inside the
#: permissions boundary (infra/tests/stacks/test_pipeline_role_within_boundary.py) without
#: importing backend code. Regenerate with ``MEDIALAKE_WRITE_FIXTURES=1``.
_FIXTURE = Path(__file__).parent / "fixtures" / "pipeline_role_s3_statements.json"


def _platform_bucket_names() -> list[str]:
    """``PlatformBuckets.NAMES``, read as source so this suite needs no aws-cdk."""
    source = (
        Path(__file__).resolve().parents[3] / "infra/constants/_services/platform_buckets.py"
    ).read_text(encoding="utf-8")
    block = source[
        source.index("NAMES: tuple[str, ...] = (") : source.index(")", source.index("NAMES"))
    ]
    names = re.findall(r'"([a-z0-9-]+)"', block)
    assert len(names) >= 14, names
    return names


def _scoped(**overrides) -> PipelineProvisioner:
    kwargs = {
        "runtime_data_bucket": _RDB,
        "derived_bucket": _DERIVED,
        "platform_bucket_template": _TEMPLATE,
        **overrides,
    }
    provisioner = _make_provisioner(**kwargs)
    provisioner._iam.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
    }
    return provisioner


def _document(tenant_id: str = "t-42") -> dict:
    provisioner = _scoped()
    provisioner.create_iam_role("pipe-001", tenant_id=tenant_id, state=None)
    return _put_role_policy_document(provisioner)


def _allows_s3(document: dict, action: str, bucket: str, key: str = "", prefix: str | None = None):
    """True when an Allow statement of ``document`` grants ``action``.

    ``bucket`` is a bucket NAME. Object actions are evaluated on ``bucket/key``, ListBucket
    on the bucket ARN with ``prefix`` as ``s3:prefix``. ``Resource`` / ``NotResource`` are
    IAM globs (``*`` crosses ``/``, as ``fnmatchcase`` does). The role policy carries no
    Deny and no other condition key on S3, so nothing else needs modelling.
    """
    from fnmatch import fnmatchcase

    def as_list(value):
        return [value] if isinstance(value, str) else list(value)

    def matches(patterns, arn):
        return any(fnmatchcase(arn, pattern) for pattern in patterns)

    bucket_arn = f"arn:aws:s3:::{bucket}"
    arn = bucket_arn if action == "s3:ListBucket" else f"{bucket_arn}/{key}"
    for statement in document["Statement"]:
        if statement.get("Effect") != "Allow":
            continue
        if not any(fnmatchcase(action, granted) for granted in as_list(statement["Action"])):
            continue
        if "NotResource" in statement:
            if matches(as_list(statement["NotResource"]), arn):
                continue
        elif not matches(as_list(statement.get("Resource", [])), arn):
            continue
        like = statement.get("Condition", {}).get("StringLike", {}).get("s3:prefix")
        if action == "s3:ListBucket" and like is not None:
            if not matches(as_list(like), prefix or ""):
                continue
        return True
    return False


def _naming_statements(document: dict, bucket: str, key: str) -> list[str]:
    """Sids of the Allow statements whose ``Resource`` reaches ``bucket/key``."""
    from fnmatch import fnmatchcase

    arn = f"arn:aws:s3:::{bucket}/{key}" if key else f"arn:aws:s3:::{bucket}"
    found = []
    for statement in document["Statement"]:
        resources = statement.get("Resource", [])
        resources = [resources] if isinstance(resources, str) else resources
        if any(fnmatchcase(arn, r) for r in resources):
            found.append(statement.get("Sid", ""))
    return found


_OBJECT_ACTIONS = ("s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:PutObjectTagging")


class TestPipelineRoleReachesPlatformBucketsOnlyByName:
    """The general grant excludes every platform bucket; named statements add tenant prefixes.

    The per-pipeline role is untagged, so its identity policy is the only control: the
    bucket policies confine TenantId-tagged principals only. This evaluates the generated
    document the way IAM would.
    """

    @pytest.mark.parametrize("name", _platform_bucket_names())
    @pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
    def test_the_general_grant_reaches_no_platform_bucket(self, name, region):
        general = _statements_by_sid(_document())["S3DataAccessGeneral"]
        bucket = f"mlake-dev-{name}-1234567-{region}"
        for target in (f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/any/key"):
            from fnmatch import fnmatchcase

            assert any(fnmatchcase(target, p) for p in general["NotResource"]), target

    @pytest.mark.parametrize(
        "name",
        [n for n in _platform_bucket_names() if n not in ("runtime-data", "derived", "uploads")],
    )
    @pytest.mark.parametrize("action", [*_OBJECT_ACTIONS, "s3:ListBucket"])
    def test_other_platform_buckets_are_unreachable(self, name, action):
        bucket = f"mlake-dev-{name}-1234567-us-east-1"
        assert not _allows_s3(_document(), action, bucket, "t-42/x", "t-42/")

    def test_the_cdk_bootstrap_bucket_is_unreachable(self):
        bucket = "cdk-hnb659fds-assets-123456789012-us-east-1"
        for action in _OBJECT_ACTIONS:
            assert not _allows_s3(_document(), action, bucket, "asset.zip")

    def test_a_customer_bucket_stays_reachable(self):
        document = _document()
        for bucket in ("customer-live-channel", "mlake-dev-archive", "mlake-dev-uploads-9999999-x"):
            assert _allows_s3(document, "s3:GetObject", bucket, "a/b.mp4")
            assert _allows_s3(document, "s3:PutObject", bucket, "a/b.mp4")
            assert _allows_s3(document, "s3:ListBucket", bucket, prefix="a/")

    def test_every_platform_access_comes_from_a_statement_that_names_the_bucket(self):
        document = _document()
        stem = "arn:aws:s3:::mlake-dev-"
        for statement in document["Statement"]:
            resources = statement.get("Resource", [])
            resources = [resources] if isinstance(resources, str) else resources
            for resource in resources:
                if not resource.startswith("arn:aws:s3:::"):
                    continue
                head = resource.split("*", 1)[0]
                assert head.startswith(stem) and len(head) > len(stem) + 3, resource

    @pytest.mark.parametrize(
        "bucket,key",
        [
            (_RDB, "executions/t-42/p/e/nodes/n/output.json"),
            (_RDB, "tenants/t-42/runs/r/artifacts/x"),
            (_RDB, "audio-models/m/async-input/a.json"),
            (_DERIVED, "tenant/t-42/assets/a/representations/r/v1/proxy.mp4"),
            (_DERIVED, "tenants/t-42/faces/live/a/t/0.jpg"),
        ],
    )
    def test_the_tenant_prefixes_are_read_write(self, bucket, key):
        document = _document()
        for action in _OBJECT_ACTIONS[:2] + ("s3:PutObjectTagging", "s3:DeleteObjectTagging"):
            assert _allows_s3(document, action, bucket, key), (action, key)
        assert "S3DataAccessGeneral" not in _naming_statements(document, bucket, key)

    @pytest.mark.parametrize(
        "bucket,key",
        [
            (_RDB, "executions/t-other/p/e/output.json"),
            (_RDB, "tenants/t-other/runs/r/x"),
            (_RDB, "agent-runs/t-42/run-1/model-calls/0/request.json"),
            (_RDB, "models/t-42/embed/job-1/0/output.json"),
            (_RDB, "webhooks/t-42/ep-1/2026/01/02/delivery-1"),
            (_RDB, "pipeline-state/t-other/p/x"),
            (_DERIVED, "tenant/t-other/assets/a/x"),
            (_DERIVED, "tenants/t-other/faces/x"),
            (_UPLOADS, "shared/t-other/u/a.mp4"),
            (_UPLOADS, "user/t-other/u/a.mp4"),
            (_UPLOADS, "scratch/t-42/u/a.txt"),
        ],
    )
    @pytest.mark.parametrize("action", _OBJECT_ACTIONS)
    def test_other_tenants_and_other_domains_are_unreachable(self, bucket, key, action):
        assert not _allows_s3(_document(), action, bucket, key)

    @pytest.mark.parametrize("key", ["shared/t-42/u/a.mp4", "user/t-42/u-1/x/a.mov"])
    def test_uploads_originals_are_read_only(self, key):
        document = _document()
        assert _allows_s3(document, "s3:GetObject", _UPLOADS, key)
        assert _allows_s3(document, "s3:GetIncompleteUpload", _UPLOADS, key)
        assert _allows_s3(document, "s3:ListMultipartUploadParts", _UPLOADS, key)
        for action in ("s3:PutObject", "s3:DeleteObject", "s3:PutObjectTagging"):
            assert not _allows_s3(document, action, _UPLOADS, key), action

    @pytest.mark.parametrize(
        "key", ["pipeline-nodes/n/1.0.0/abc/handler.zip", "pipeline-trigger/x.zip"]
    )
    def test_deployable_code_is_read_only(self, key):
        document = _document()
        assert _allows_s3(document, "s3:GetObject", _RDB, key)
        for action in ("s3:PutObject", "s3:DeleteObject", "s3:PutObjectTagging"):
            assert not _allows_s3(document, action, _RDB, key), action

    def test_the_completion_buffer_is_read_and_delete_for_the_tenant(self):
        document = _document()
        key = "completion-buffer/t-42/mediaconvert/job-1.json"
        assert _allows_s3(document, "s3:GetObject", _RDB, key)
        assert _allows_s3(document, "s3:DeleteObject", _RDB, key)
        assert not _allows_s3(document, "s3:PutObject", _RDB, key)
        assert not _allows_s3(document, "s3:GetObject", _RDB, "completion-buffer/t-other/j.json")

    @pytest.mark.parametrize(
        "bucket,prefix,allowed",
        [
            (_RDB, "executions/t-42/p/", True),
            (_RDB, "completion-buffer/t-42/", True),
            (_RDB, "executions/t-other/", False),
            (_RDB, "agent-runs/t-42/", False),
            (_RDB, "", False),
            (_DERIVED, "tenant/t-42/assets/", True),
            (_DERIVED, "tenant/t-other/", False),
            (_UPLOADS, "shared/t-42/", True),
            (_UPLOADS, "shared/t-other/", False),
        ],
    )
    def test_listing_follows_the_same_prefixes(self, bucket, prefix, allowed):
        assert _allows_s3(_document(), "s3:ListBucket", bucket, prefix=prefix) is allowed

    def test_the_statements_match_the_checked_in_fixture(self):
        """The infra suite checks this fixture against the permissions boundary."""
        statements = [
            s for s in _document()["Statement"] if any(a.startswith("s3:") for a in s["Action"])
        ]
        if os.environ.get("MEDIALAKE_WRITE_FIXTURES") == "1":
            _FIXTURE.parent.mkdir(exist_ok=True)
            _FIXTURE.write_text(json.dumps(statements, indent=2) + "\n", encoding="utf-8")
        assert json.loads(_FIXTURE.read_text(encoding="utf-8")) == statements, (
            "the generated S3 statements changed; regenerate the fixture with "
            "MEDIALAKE_WRITE_FIXTURES=1 and re-run the infra boundary test"
        )


class TestPipelineRoleFailsClosed:
    """Without its inputs the generator refuses; it never falls back to a wildcard."""

    @pytest.mark.parametrize(
        "overrides,tenant_id,message",
        [
            ({}, None, "tenant_id"),
            ({}, "", "tenant_id"),
            ({"runtime_data_bucket": ""}, "t-42", "runtime_data_bucket"),
            ({"derived_bucket": ""}, "t-42", "derived_bucket"),
            ({"platform_bucket_template": ""}, "t-42", "PLATFORM_BUCKET_ARN_TEMPLATE"),
            (
                {"platform_bucket_template": "arn:aws:s3:::mlake-dev-*"},
                "t-42",
                "PLATFORM_BUCKET_ARN_TEMPLATE",
            ),
            (
                {"platform_bucket_template": "arn:aws:s3:::other-prod-{name}-1234567-*"},
                "t-42",
                "do not cover",
            ),
        ],
    )
    def test_a_missing_input_raises_and_no_policy_is_written(
        self, monkeypatch, overrides, tenant_id, message
    ):
        for var in ("RUNTIME_DATA_BUCKET", "DERIVED_BUCKET", "PLATFORM_BUCKET_ARN_TEMPLATE"):
            monkeypatch.delenv(var, raising=False)
        provisioner = _scoped(**overrides)
        with pytest.raises(PipelineRoleScopeError, match=message):
            provisioner.create_iam_role("pipe-001", tenant_id=tenant_id, state=None)
        provisioner._iam.put_role_policy.assert_not_called()
        provisioner._iam.create_role.assert_not_called()

    def test_the_inputs_are_read_from_the_deploy_workers_environment(self, monkeypatch):
        monkeypatch.setenv("RUNTIME_DATA_BUCKET", _RDB)
        monkeypatch.setenv("DERIVED_BUCKET", _DERIVED)
        monkeypatch.setenv("PLATFORM_BUCKET_ARN_TEMPLATE", _TEMPLATE)
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id="t-42", state=None)
        general = _statements_by_sid(_put_role_policy_document(provisioner))["S3DataAccessGeneral"]
        assert general["NotResource"] == [
            "arn:aws:s3:::mlake-dev-*-1234567-*",
            "arn:aws:s3:::cdk-*",
        ]


# ---------------------------------------------------------------------------
# create_trigger_resources
# ---------------------------------------------------------------------------


class TestCreateTriggerResources:
    def test_creates_queue_dlq_and_rules(self):
        provisioner = _make_provisioner()
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:queue"}
        }
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/test-rule"
        }

        from domain.models import TriggerConfig

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={"source": ["media-lake.assets"]},
            )
        ]

        result = provisioner.create_trigger_resources(
            "pipe-001", triggers, "mlake-dev-events", "sfn-arn"
        )

        assert result.queue_arn != ""
        assert result.dlq_arn != ""
        assert len(result.rule_arns) == 1

    def test_grants_eventbridge_sendmessage_policy_on_queue(self):
        """The queue must authorize events.amazonaws.com to deliver, scoped to the rule."""
        import json

        provisioner = _make_provisioner()
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:queue"}
        }
        rule_arn = "arn:aws:events:us-east-1:123456789012:rule/test-rule"
        provisioner._events.put_rule.return_value = {"RuleArn": rule_arn}

        from domain.models import TriggerConfig

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={"source": ["media-lake.assets"]},
            )
        ]

        provisioner.create_trigger_resources("pipe-001", triggers, "mlake-dev-events", "sfn-arn")

        provisioner._sqs.set_queue_attributes.assert_called_once()
        kwargs = provisioner._sqs.set_queue_attributes.call_args.kwargs
        policy = json.loads(kwargs["Attributes"]["Policy"])
        stmt = policy["Statement"][0]
        assert stmt["Effect"] == "Allow"
        assert stmt["Principal"] == {"Service": "events.amazonaws.com"}
        assert stmt["Action"] == "sqs:SendMessage"
        assert stmt["Condition"]["ArnEquals"]["aws:SourceArn"] == [rule_arn]

    def test_empty_triggers_returns_empty(self):
        provisioner = _make_provisioner()
        result = provisioner.create_trigger_resources("pipe-001", [], "bus", "sfn")
        assert result.queue_arn == ""
        assert result.rule_arns == []

    def test_uses_short_bounded_target_id(self):
        """PutTargets must use the short id — never a 65-char blob."""
        provisioner = _make_provisioner(resource_prefix="mlv27")
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:queue"}
        }
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/r"
        }

        from domain.models import TriggerConfig

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={"source": ["media-lake.assets"]},
            )
        ]
        provisioner.create_trigger_resources(
            "21e25643-7578-42bb-8cba-ec53258c9ecd", triggers, "mlake-dev-events", "sfn-arn"
        )

        put_kwargs = provisioner._events.put_targets.call_args.kwargs
        target = put_kwargs["Targets"][0]
        assert re.fullmatch(r"t0-[0-9a-f]{6}", target["Id"])
        assert len(target["Id"]) <= 64

    def test_replaces_pre_existing_target_before_put(self):
        """A stale target (old id scheme) is removed before the new one is attached."""
        provisioner = _make_provisioner()
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:queue"}
        }
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/r"
        }
        provisioner._events.list_targets_by_rule.return_value = {
            "Targets": [{"Id": "mlake-dev-pipe-rule-pipe-001-0-target"}]
        }

        from domain.models import TriggerConfig

        triggers = [TriggerConfig(trigger_type="eventbridge", event_pattern={"source": ["x"]})]
        provisioner.create_trigger_resources("pipe-001", triggers, "mlake-dev-events", "sfn-arn")

        remove_kwargs = provisioner._events.remove_targets.call_args.kwargs
        assert remove_kwargs["Ids"] == ["mlake-dev-pipe-rule-pipe-001-0-target"]
        provisioner._events.put_targets.assert_called_once()


class TestCreateEventSourceMapping:
    def test_idempotent_when_pre_list_misses_but_create_conflicts(self):
        """If the pre-create list misses the mapping, a create conflict recovers the UUID."""
        provisioner = _make_provisioner()
        # First list (pre-check) misses; second list (post-conflict) finds it.
        provisioner._lambda.list_event_source_mappings.side_effect = [
            {"EventSourceMappings": []},
            {"EventSourceMappings": [{"UUID": "esm-existing"}]},
        ]
        provisioner._lambda.create_event_source_mapping.side_effect = _make_client_error(
            "ResourceConflictException"
        )

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
        )

        assert uuid == "esm-existing"
        provisioner._lambda.create_event_source_mapping.assert_called_once()

    def test_create_path_uses_enabled_true_by_default(self):
        """New ESM create call passes Enabled=True by default."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.return_value = {"UUID": "new-esm"}

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
        )

        call_kwargs = provisioner._lambda.create_event_source_mapping.call_args.kwargs
        assert call_kwargs["Enabled"] is True

    def test_create_path_passes_enabled_false_when_requested(self):
        """New ESM create call passes Enabled=False when enabled=False."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.return_value = {"UUID": "new-esm"}

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            enabled=False,
        )

        call_kwargs = provisioner._lambda.create_event_source_mapping.call_args.kwargs
        assert call_kwargs["Enabled"] is False

    def test_existing_esm_is_aligned_to_disabled_when_enabled_false(self):
        """When an ESM already exists and enabled=False, update_event_source_mapping is called."""
        provisioner = _make_provisioner()
        # Pre-check list finds an Enabled ESM.
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {
                    "UUID": "esm-live",
                    "State": "Enabled",
                    "ScalingConfig": {"MaximumConcurrency": 40},
                }
            ]
        }

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            enabled=False,
        )

        assert uuid == "esm-live"
        # The toggle helper must have called update_event_source_mapping to disable.
        provisioner._lambda.update_event_source_mapping.assert_called_once_with(
            UUID="esm-live", Enabled=False
        )
        # No new ESM should have been created.
        provisioner._lambda.create_event_source_mapping.assert_not_called()

    def test_existing_esm_no_op_when_already_in_desired_state(self):
        """When ESM exists and is already Disabled and enabled=False, no update call is made."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {
                    "UUID": "esm-off",
                    "State": "Disabled",
                    "ScalingConfig": {"MaximumConcurrency": 40},
                }
            ]
        }

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            enabled=False,
        )

        assert uuid == "esm-off"
        provisioner._lambda.update_event_source_mapping.assert_not_called()
        provisioner._lambda.create_event_source_mapping.assert_not_called()

    @pytest.mark.parametrize(("limit", "cap"), [(40, 40), (10, 10), (1, 2), (5000, 1000)])
    def test_create_always_caps_pollers(self, limit, cap):
        """A new ESM always gets a MaximumConcurrency, clamped into AWS's 2–1000.

        A limit of 1 used to send no ScalingConfig at all, which is no cap.
        """
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.return_value = {"UUID": "new-esm"}

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            maximum_concurrency=limit,
        )

        call_kwargs = provisioner._lambda.create_event_source_mapping.call_args.kwargs
        assert call_kwargs["ScalingConfig"] == {"MaximumConcurrency": cap}

    def test_existing_esm_cap_is_aligned_to_a_changed_limit(self):
        """An ESM keeps its creation-time cap unless the deploy moves it."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {
                    "UUID": "esm-live",
                    "State": "Enabled",
                    "ScalingConfig": {"MaximumConcurrency": 40},
                }
            ]
        }

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            maximum_concurrency=10,
        )

        provisioner._lambda.update_event_source_mapping.assert_called_once_with(
            UUID="esm-live", ScalingConfig={"MaximumConcurrency": 10}
        )
        provisioner._lambda.create_event_source_mapping.assert_not_called()

    def test_existing_esm_without_a_cap_gets_one(self):
        """A mapping created when the limit was 1 has no ScalingConfig at all."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [{"UUID": "esm-live", "State": "Enabled"}]
        }

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            maximum_concurrency=1,
        )

        provisioner._lambda.update_event_source_mapping.assert_called_once_with(
            UUID="esm-live", ScalingConfig={"MaximumConcurrency": 2}
        )

    def test_cap_alignment_waits_out_a_mapping_mid_toggle(self, monkeypatch):
        """Right after the enable toggle the mapping answers ResourceInUseException."""
        import infra.provisioner as provisioner_module

        monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {
                    "UUID": "esm-live",
                    "State": "Disabled",
                    "ScalingConfig": {"MaximumConcurrency": 40},
                }
            ]
        }
        in_use = _make_client_error("ResourceInUseException")
        provisioner._lambda.update_event_source_mapping.side_effect = [None, in_use, in_use, None]

        provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            maximum_concurrency=10,
            enabled=True,
        )

        calls = provisioner._lambda.update_event_source_mapping.call_args_list
        assert calls[0].kwargs == {"UUID": "esm-live", "Enabled": True}
        assert calls[-1].kwargs == {"UUID": "esm-live", "ScalingConfig": {"MaximumConcurrency": 10}}
        assert len(calls) == 4

    def test_cap_alignment_failure_does_not_fail_the_deploy(self, monkeypatch):
        """The trigger's own count still holds the limit; the next deploy retries the cap."""
        import infra.provisioner as provisioner_module

        monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {
            "EventSourceMappings": [
                {
                    "UUID": "esm-live",
                    "State": "Enabled",
                    "ScalingConfig": {"MaximumConcurrency": 40},
                }
            ]
        }
        provisioner._lambda.update_event_source_mapping.side_effect = _make_client_error(
            "AccessDeniedException"
        )

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            maximum_concurrency=10,
        )

        assert uuid == "esm-live"
        provisioner._lambda.update_event_source_mapping.assert_called_once()

    def test_create_trigger_resources_passes_enabled_to_esm(self):
        """create_trigger_resources forwards enabled=False into _create_event_source_mapping."""
        from domain.models import TriggerConfig

        provisioner = _make_provisioner()
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:queue"}
        }
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/test-rule"
        }
        # Pre-check list is empty so create path is taken.
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.return_value = {"UUID": "new-esm"}
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:trigger"
        }
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:trigger"
            }
        }
        provisioner._s3.head_object.return_value = {}

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={"source": ["media-lake.assets"]},
            )
        ]

        provisioner.create_trigger_resources(
            "pipe-001",
            triggers,
            "mlake-dev-events",
            "sfn-arn",
            trigger_lambda_code_bucket="my-bucket",
            trigger_lambda_code_key="trigger.zip",
            trigger_lambda_role_arn="arn:aws:iam::123456789012:role/trigger-role",
            enabled=False,
        )

        call_kwargs = provisioner._lambda.create_event_source_mapping.call_args.kwargs
        assert call_kwargs["Enabled"] is False

    def test_create_waits_out_iam_trust_propagation(self, monkeypatch):
        """The trigger role is created a few calls before this ESM, and Lambda validates
        that the function's role trusts lambda.amazonaws.com at CreateEventSourceMapping.
        For the first seconds of a new role's life it answers
        'Please add Lambda as a Trusted Entity for arn:...:role/...-trigger' — the SAME
        IAM-propagation window as the create_function path, one API later. Reproduced on a
        fresh environment's hydration (Default-Office-Pipeline, 123456789012): the deploy
        rolled back, deleted the role, and left the pipeline intermittently 'failed'.
        Retry, then succeed."""
        import infra.provisioner as prov_module

        sleeps: list[int] = []
        monkeypatch.setattr(prov_module.time, "sleep", lambda s: sleeps.append(s))
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        not_yet = _make_client_error(
            "InvalidParameterValueException",
            "Please add Lambda as a Trusted Entity for arn:aws:iam::123456789012:role/"
            "ml2-dev-pipe-role-Default-Office-Pipeline-4d4d34a19300-trigger",
        )
        provisioner._lambda.create_event_source_mapping.side_effect = [
            not_yet,
            not_yet,
            {"UUID": "new-esm"},
        ]

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
        )

        assert uuid == "new-esm"
        assert provisioner._lambda.create_event_source_mapping.call_count == 3
        assert len(sleeps) == 2 and all(s > 0 for s in sleeps)

    def test_create_waits_out_iam_permission_propagation(self, monkeypatch):
        """The same window for the role's inline SQS grant: CreateEventSourceMapping
        checks the execution role can read the queue, and the SQSAccess statement was
        put moments earlier. Fresh installs failed an occasional pipeline with this, a
        different one each time, the grant present on inspection. Retry, then succeed."""
        import infra.provisioner as prov_module

        sleeps: list[int] = []
        monkeypatch.setattr(prov_module.time, "sleep", lambda s: sleeps.append(s))
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        not_yet = _make_client_error(
            "InvalidParameterValueException",
            "The function execution role does not have permissions to call ReceiveMessage on SQS",
        )
        provisioner._lambda.create_event_source_mapping.side_effect = [not_yet, {"UUID": "new-esm"}]

        uuid = provisioner._create_event_source_mapping(
            function_name="m2n-ngt-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:m2n-ngt-pipe-x-trigger",
        )

        assert uuid == "new-esm"
        assert provisioner._lambda.create_event_source_mapping.call_count == 2
        assert len(sleeps) == 1

    def test_create_gives_up_after_the_trust_propagation_window(self, monkeypatch):
        """Past the window the error is real and must surface — it is not retried forever."""
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.side_effect = _make_client_error(
            "InvalidParameterValueException",
            "Please add Lambda as a Trusted Entity for arn:aws:iam::123456789012:role/"
            "ml2-dev-pipe-role-x-trigger",
        )

        with pytest.raises(ClientError):
            provisioner._create_event_source_mapping(
                function_name="ml2-dev-pipe-x-trigger",
                queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            )

        assert provisioner._lambda.create_event_source_mapping.call_count == 8

    def test_create_does_not_retry_other_invalid_parameter_errors(self, monkeypatch):
        """Only the trust-propagation message is retried; a genuinely bad parameter is not."""
        import infra.provisioner as prov_module

        monkeypatch.setattr(prov_module.time, "sleep", lambda s: None)
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.return_value = {"EventSourceMappings": []}
        provisioner._lambda.create_event_source_mapping.side_effect = _make_client_error(
            "InvalidParameterValueException",
            "Queue visibility timeout: 30 seconds is less than function timeout: 900 seconds",
        )

        with pytest.raises(ClientError):
            provisioner._create_event_source_mapping(
                function_name="ml2-dev-pipe-x-trigger",
                queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
            )

        assert provisioner._lambda.create_event_source_mapping.call_count == 1

    def test_create_still_absorbs_resource_conflict_through_the_wrapper(self):
        """Routing through the propagation wrapper must not break the existing conflict
        recovery: ResourceConflictException is not a propagation signature, so the wrapper
        re-raises it and the method's own handler re-lists and returns the live UUID."""
        provisioner = _make_provisioner()
        provisioner._lambda.list_event_source_mappings.side_effect = [
            {"EventSourceMappings": []},
            {"EventSourceMappings": [{"UUID": "esm-existing"}]},
        ]
        provisioner._lambda.create_event_source_mapping.side_effect = _make_client_error(
            "ResourceConflictException"
        )

        uuid = provisioner._create_event_source_mapping(
            function_name="ml2-dev-pipe-x-trigger",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-x-trigger",
        )

        assert uuid == "esm-existing"
        provisioner._lambda.create_event_source_mapping.assert_called_once()


# ---------------------------------------------------------------------------
# deprovision_pipeline (idempotent)
# ---------------------------------------------------------------------------


class TestDeprovisionPipeline:
    def test_deletes_all_resources(self):
        provisioner = _make_provisioner()
        provisioner._sqs.get_queue_url.return_value = {"QueueUrl": "https://sqs/q"}
        provisioner._events.list_targets_by_rule.return_value = {"Targets": [{"Id": "t1"}]}

        resources = ProvisionedResources(
            lambda_arns={"node1": "arn:lambda:fn1"},
            sfn_arn="arn:states:sfn1",
            iam_role_arns={"role1": "arn:iam:role1"},
            sqs_queue_arns={"queue1": "arn:aws:sqs:us-east-1:123456789012:queue1"},
            eventbridge_rule_arns={"rule1": "arn:events:rule1"},
        )

        # Mock IAM paginator
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [{"AttachedPolicies": []}]
        provisioner._iam.get_paginator.return_value = mock_paginator

        provisioner.deprovision_pipeline("pipe-001", resources)

        provisioner._lambda.delete_function.assert_called_once()
        provisioner._sfn.delete_state_machine.assert_called_once()

    def test_idempotent_on_already_deleted_lambda(self):
        provisioner = _make_provisioner()
        provisioner._lambda.delete_function.side_effect = _make_client_error(
            "ResourceNotFoundException"
        )

        resources = ProvisionedResources(
            lambda_arns={"node1": "arn:lambda:fn1"},
        )

        # Should not raise
        provisioner.deprovision_pipeline("pipe-001", resources)

    def test_idempotent_on_already_deleted_sfn(self):
        provisioner = _make_provisioner()
        provisioner._sfn.delete_state_machine.side_effect = _make_client_error(
            "StateMachineDoesNotExist"
        )

        resources = ProvisionedResources(sfn_arn="arn:states:sfn1")
        provisioner.deprovision_pipeline("pipe-001", resources)

    def test_idempotent_on_already_deleted_iam_role(self):
        provisioner = _make_provisioner()
        mock_paginator = MagicMock()
        mock_paginator.paginate.side_effect = _make_client_error("NoSuchEntity")
        provisioner._iam.get_paginator.return_value = mock_paginator

        resources = ProvisionedResources(
            iam_role_arns={"role1": "arn:iam:role1"},
        )
        # The NoSuchEntity from paginator is caught
        provisioner.deprovision_pipeline("pipe-001", resources)


class TestDeleteLambdaDeletesTheFunction:
    """A manifest ARN is version-qualified; deleting by it would leave ``$LATEST``."""

    ARN = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-0ff3-ingest"

    def test_version_qualifier_is_stripped(self):
        provisioner = _make_provisioner()
        provisioner._delete_lambda(f"{self.ARN}:7")
        provisioner._lambda.delete_function.assert_called_once_with(FunctionName=self.ARN)

    def test_unqualified_arn_and_bare_name_pass_through(self):
        provisioner = _make_provisioner()
        provisioner._delete_lambda(self.ARN)
        provisioner._delete_lambda("mlake-dev-pipe-0ff3-ingest")
        assert [
            c.kwargs["FunctionName"] for c in provisioner._lambda.delete_function.mock_calls
        ] == [
            self.ARN,
            "mlake-dev-pipe-0ff3-ingest",
        ]

    def test_the_function_log_group_goes_with_it(self):
        """``apply_log_retention`` creates the group up front; Lambda never removes it."""
        provisioner = _make_provisioner()
        provisioner._delete_lambda(f"{self.ARN}:7")
        provisioner._logs.delete_log_group.assert_called_once_with(
            logGroupName="/aws/lambda/mlake-dev-pipe-0ff3-ingest"
        )

    def test_a_missing_log_group_is_not_an_error(self):
        provisioner = _make_provisioner()
        provisioner._logs.delete_log_group.side_effect = _make_client_error(
            "ResourceNotFoundException"
        )
        provisioner._delete_lambda(f"{self.ARN}:7")

    def test_log_group_is_deleted_even_when_the_function_was_already_gone(self):
        provisioner = _make_provisioner()
        provisioner._lambda.delete_function.side_effect = _make_client_error(
            "ResourceNotFoundException"
        )
        provisioner._delete_lambda(f"{self.ARN}:7")
        provisioner._logs.delete_log_group.assert_called_once()


# ---------------------------------------------------------------------------
# Full provision_pipeline flow
# ---------------------------------------------------------------------------


class TestProvisionPipelineFlow:
    def test_full_provision_with_trigger(self):
        provisioner = _make_provisioner()

        # S3 pre-flight
        provisioner._s3.head_object.return_value = {}

        # IAM
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/pipe-role"}
        }

        # Lambda
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:node-fn"
        }

        # SFN
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:pipe-sfn"
        }

        # SQS
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/q"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:q"}
        }

        # EventBridge
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/r"
        }

        config = PipelineConfiguration(
            nodes=[
                _make_trigger_node(),
                _make_node(),
            ],
            edges=[],
        )
        node_packages = {
            "transcode-video": "s3://nodes/transcode-video/package.zip",
        }

        result = provisioner.provision_pipeline(
            pipeline_id="pipe-001",
            tenant_id="t1",
            caller_tenant_id="t1",
            configuration=config,
            event_bus_name="mlake-dev-events",
            node_packages=node_packages,
        )

        assert result.sfn_arn != ""
        assert "transcode_video" in result.lambda_arns
        assert len(result.iam_role_arns) == 1
        assert result.trigger_resources is not None
        assert len(result.trigger_resources.rule_arns) == 1

    def test_provision_skips_trigger_nodes_for_lambda_creation(self):
        """Trigger nodes should not get Lambda functions created."""
        provisioner = _make_provisioner()
        provisioner._s3.head_object.return_value = {}
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/r"}
        }
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:sfn"
        }
        # SQS mocks for trigger resource creation
        provisioner._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/q"}
        provisioner._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:q"}
        }
        provisioner._events.put_rule.return_value = {
            "RuleArn": "arn:aws:events:us-east-1:123456789012:rule/r"
        }

        config = PipelineConfiguration(
            nodes=[_make_trigger_node()],
            edges=[],
        )

        result = provisioner.provision_pipeline(
            pipeline_id="pipe-002",
            tenant_id="t1",
            caller_tenant_id="t1",
            configuration=config,
            event_bus_name="bus",
            node_packages={},
        )

        # No node Lambdas should be created for trigger nodes
        provisioner._lambda.create_function.assert_not_called()
        assert len(result.lambda_arns) == 0


# ---------------------------------------------------------------------------
# Resource naming
# ---------------------------------------------------------------------------


class TestResourceNaming:
    # Non-UUID id "abc" has no 12-hex tail, so the uid is a deterministic
    # sha256(id)[:12] = "ba7816bf8f01". The load-bearing head and the trailing
    # uid are always present; the friendly name (when set) sits in the middle.
    UID_ABC = "ba7816bf8f01"

    def test_sfn_name_id_only_fallback(self):
        # No friendly name set → id-only form, head + uid preserved.
        p = _make_provisioner()
        assert p._pipeline_sfn_name("abc") == f"mlake-dev-pipeline-{self.UID_ABC}"

    def test_lambda_name_id_only_fallback(self):
        p = _make_provisioner()
        assert p._pipeline_lambda_name("abc", "my_node") == f"mlake-dev-pipe-{self.UID_ABC}-my_node"

    def test_role_name_id_only_fallback(self):
        p = _make_provisioner()
        assert p._pipeline_role_name("abc") == f"mlake-dev-pipe-role-{self.UID_ABC}"

    def test_queue_name_id_only_fallback(self):
        p = _make_provisioner()
        assert p._pipeline_queue_name("abc") == f"mlake-dev-pipe-{self.UID_ABC}-trigger"

    def test_dlq_name_id_only_fallback(self):
        p = _make_provisioner()
        assert p._pipeline_dlq_name("abc") == f"mlake-dev-pipe-{self.UID_ABC}-trigger-dlq"

    def test_rule_name_id_only_fallback(self):
        p = _make_provisioner()
        assert p._pipeline_rule_name("abc", 0) == f"mlake-dev-pipe-rule-{self.UID_ABC}-0"

    def test_friendly_name_embedded_in_every_resource(self):
        # When the friendly name is set, it is slugified into the middle of the
        # name across ALL per-pipeline resources, while the head and uid stay put.
        p = _make_provisioner()
        p.set_pipeline_name("My Cool Pipeline")
        assert p._pipeline_sfn_name("abc") == f"mlake-dev-pipeline-My-Cool-Pipeline-{self.UID_ABC}"
        assert (
            p._pipeline_lambda_name("abc", "my_node")
            == f"mlake-dev-pipe-My-Cool-Pipeline-{self.UID_ABC}-my_node"
        )
        assert (
            p._pipeline_role_name("abc") == f"mlake-dev-pipe-role-My-Cool-Pipeline-{self.UID_ABC}"
        )
        assert (
            p._pipeline_queue_name("abc")
            == f"mlake-dev-pipe-My-Cool-Pipeline-{self.UID_ABC}-trigger"
        )
        assert (
            p._pipeline_rule_name("abc", 0)
            == f"mlake-dev-pipe-rule-My-Cool-Pipeline-{self.UID_ABC}-0"
        )

    def test_friendly_name_preserves_iam_scoping_head(self):
        # The IAM policies scope by {prefix}-{env}-pipeline-* / -pipe-*; the
        # friendly name must never disturb that head.
        p = _make_provisioner()
        p.set_pipeline_name("anything at all")
        assert p._pipeline_sfn_name("abc").startswith("mlake-dev-pipeline-")
        assert p._pipeline_role_name("abc").startswith("mlake-dev-pipe-role-")

    def test_set_pipeline_name_none_clears(self):
        p = _make_provisioner()
        p.set_pipeline_name("X")
        p.set_pipeline_name(None)
        assert p._pipeline_sfn_name("abc") == f"mlake-dev-pipeline-{self.UID_ABC}"

    def test_target_id_format_and_bounds(self):
        # Short, distinct-per-target id: "t{index}-{6 hex}". The rule name (not
        # the target id) scopes the pipeline, so the id only needs within-rule
        # uniqueness and must stay well under EventBridge's 64-char limit for
        # ANY resource-prefix length (the old "{rule_name}-target" scheme hit 65
        # chars for a 5-char prefix and PutTargets rejected it).
        p = _make_provisioner(resource_prefix="mlv27")
        target_id = p._pipeline_target_id()
        assert re.fullmatch(r"t0-[0-9a-f]{6}", target_id)
        assert len(target_id) <= 64

    def test_target_id_varies_per_target_on_same_rule(self):
        # A rule may carry several targets in future; each must get a distinct id.
        p = _make_provisioner()
        ids = {p._pipeline_target_id(i) for i in range(3)}
        assert len(ids) == 3
        # Even repeated calls for the same slot vary (random token).
        assert p._pipeline_target_id(0) != p._pipeline_target_id(0)


# ---------------------------------------------------------------------------
# Resource naming across the full prefix / environment range
# ---------------------------------------------------------------------------

# Deployment contract: resource_prefix is alphanumeric and 2-6 chars; the
# environment is alphanumeric and 2-4 chars. Every per-pipeline resource name
# the provisioner builds must be a *valid* name for its AWS service — correct
# character set AND within the service's length limit — across that entire
# range, for the shortest and longest prefix/env alike. This is the regression
# guard for the 5-char-prefix deploy failures (EventBridge PutTargets 64-char
# limit; IAM CreateRole authorization).

# Alphanumeric samples spanning every allowed length.
_PREFIXES = ["ml", "ml2", "mlv2", "mlv27", "mlv27a"]  # lengths 2..6
_ENVIRONMENTS = ["dv", "dev", "prod"]  # lengths 2..4

# AWS service limits (bare-name form, not ARNs).
_LAMBDA_MAX = 64
_ROLE_MAX = 64
_RULE_MAX = 64
_TARGET_MAX = 64
_SQS_MAX = 80
_SFN_MAX = 80

# Per-service legal character sets.
_ALNUM_US_HYPHEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")  # Lambda / SQS / Step Functions
_EVENTBRIDGE_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")  # EventBridge rule name / target id
_IAM_ROLE_RE = re.compile(r"^[A-Za-z0-9_+=,.@\-]+$")  # IAM role name


@pytest.mark.parametrize("environment", _ENVIRONMENTS)
@pytest.mark.parametrize("prefix", _PREFIXES)
class TestResourceNamingAcrossPrefixRange:
    """Every per-pipeline resource name is valid for prefix 2-6 / env 2-4."""

    # A realistic 36-char pipeline UUID (the id from the real deploy failure).
    PIPELINE_ID = "21e25643-7578-42bb-8cba-ec53258c9ecd"
    NODE_ALIAS = "source_media_info"

    @staticmethod
    def _provisioner(prefix: str, environment: str) -> PipelineProvisioner:
        return _make_provisioner(resource_prefix=prefix, environment=environment)

    def test_iam_role_name(self, prefix, environment):
        name = self._provisioner(prefix, environment)._pipeline_role_name(self.PIPELINE_ID)
        assert _IAM_ROLE_RE.fullmatch(name), name
        assert len(name) <= _ROLE_MAX, name
        # Must fall under the provisioner's `iam:CreateRole` policy wildcard
        # (`{prefix}-{env}-pipe-role-*`) or CreateRole is denied at deploy time.
        assert name.startswith(f"{prefix}-{environment}-pipe-role-"), name

    def test_node_lambda_name(self, prefix, environment):
        name = self._provisioner(prefix, environment)._pipeline_lambda_name(
            self.PIPELINE_ID, self.NODE_ALIAS
        )
        assert _ALNUM_US_HYPHEN_RE.fullmatch(name), name
        assert len(name) <= _LAMBDA_MAX, name
        # Must fall under the `lambda:*` policy wildcard (`{prefix}-{env}-pipe-*`).
        assert name.startswith(f"{prefix}-{environment}-pipe-"), name

    def test_trigger_lambda_name(self, prefix, environment):
        name = self._provisioner(prefix, environment)._pipeline_trigger_lambda_name(
            self.PIPELINE_ID
        )
        assert _ALNUM_US_HYPHEN_RE.fullmatch(name), name
        assert len(name) <= _LAMBDA_MAX, name
        assert name.startswith(f"{prefix}-{environment}-pipe-"), name

    def test_sfn_name(self, prefix, environment):
        name = self._provisioner(prefix, environment)._pipeline_sfn_name(self.PIPELINE_ID)
        assert _ALNUM_US_HYPHEN_RE.fullmatch(name), name
        assert len(name) <= _SFN_MAX, name
        # Must fall under the `states:*` policy wildcard (`{prefix}-{env}-pipeline-*`).
        assert name.startswith(f"{prefix}-{environment}-pipeline-"), name

    def test_queue_and_dlq_names(self, prefix, environment):
        p = self._provisioner(prefix, environment)
        for name in (
            p._pipeline_queue_name(self.PIPELINE_ID),
            p._pipeline_dlq_name(self.PIPELINE_ID),
        ):
            assert _ALNUM_US_HYPHEN_RE.fullmatch(name), name
            assert len(name) <= _SQS_MAX, name

    def test_eventbridge_rule_name(self, prefix, environment):
        name = self._provisioner(prefix, environment)._pipeline_rule_name(self.PIPELINE_ID, 0)
        assert _EVENTBRIDGE_RE.fullmatch(name), name
        assert len(name) <= _RULE_MAX, name

    def test_eventbridge_target_id(self, prefix, environment):
        # The failure the whole change guards against: PutTargets rejects a
        # target id over 64 chars. The id must be valid regardless of prefix/env.
        target_id = self._provisioner(prefix, environment)._pipeline_target_id()
        assert _EVENTBRIDGE_RE.fullmatch(target_id), target_id
        assert len(target_id) <= _TARGET_MAX, target_id

    def test_long_friendly_name_stays_within_bounds_and_keeps_head(self, prefix, environment):
        # A very long friendly name must never push any resource name over its
        # service limit, and must never disturb the load-bearing head that the
        # IAM policies scope on. The uid (last hex segment) must also survive.
        p = self._provisioner(prefix, environment)
        p.set_pipeline_name("A Really Very Long Pipeline Name " * 5)
        checks = [
            (p._pipeline_sfn_name(self.PIPELINE_ID), _SFN_MAX, f"{prefix}-{environment}-pipeline-"),
            (
                p._pipeline_lambda_name(self.PIPELINE_ID, self.NODE_ALIAS),
                _LAMBDA_MAX,
                f"{prefix}-{environment}-pipe-",
            ),
            (
                p._pipeline_role_name(self.PIPELINE_ID),
                _ROLE_MAX,
                f"{prefix}-{environment}-pipe-role-",
            ),
            (
                p._pipeline_rule_name(self.PIPELINE_ID, 0),
                _RULE_MAX,
                f"{prefix}-{environment}-pipe-rule-",
            ),
        ]
        for name, limit, head in checks:
            assert len(name) <= limit, name
            assert name.startswith(head), name
            # The 12-hex uid must survive intact somewhere in the tail.
            assert re.search(r"ec53258c9ecd", name), name


# ---------------------------------------------------------------------------
# provision_pipeline — new optional params (Part 2)
# ---------------------------------------------------------------------------


class TestProvisionPipelineNewParams:
    """Verify that node_runtimes / layer_arns_resolver / service_env thread
    through provision_pipeline to the underlying create_node_lambda call.
    """

    def _setup_provisioner(self) -> PipelineProvisioner:
        provisioner = _make_provisioner()
        provisioner._s3.head_object.return_value = {}
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/pipe-role"}
        }
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:node-fn"
        }
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:pipe-sfn"
        }
        return provisioner

    def test_node_runtime_layer_arns_service_env_are_threaded(self):
        """Calling provision_pipeline with node_runtimes/layer_arns_resolver/service_env
        must result in create_node_lambda receiving the correct Runtime, Layers, and env."""
        provisioner = self._setup_provisioner()

        config = PipelineConfiguration(
            nodes=[_make_node(node_type="some-type", alias="some_node")],
            edges=[],
        )
        node_packages = {"some-type": "s3://bucket/some-type/package.zip"}

        result = provisioner.provision_pipeline(
            pipeline_id="pipe-param-test",
            tenant_id="tenant-X",
            caller_tenant_id="tenant-X",
            configuration=config,
            event_bus_name="bus",
            node_packages=node_packages,
            node_runtimes={"some-type": "nodejs24.x"},
            layer_arns_resolver=lambda r: ["arn:js"],
            service_env={"MODELS_SERVICE_URL": "https://api"},
        )

        assert "some_node" in result.lambda_arns

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        # Runtime must be what was specified in node_runtimes
        assert call_kwargs["Runtime"] == "nodejs24.x"
        # layer_arns_resolver must have been called with the resolved runtime
        assert call_kwargs["Layers"] == ["arn:js"]
        # service_env must be merged into the Lambda environment
        env_vars = call_kwargs["Environment"]["Variables"]
        assert env_vars["MODELS_SERVICE_URL"] == "https://api"
        # Identity vars must still be present and authoritative
        assert env_vars["PIPELINE_ID"] == "pipe-param-test"
        assert env_vars["NODE_TYPE"] == "some-type"
        assert env_vars["NODE_ALIAS"] == "some_node"

    def test_existing_provision_pipeline_calls_without_new_params_still_pass(self):
        """Calling provision_pipeline without the new optional params uses defaults."""
        provisioner = self._setup_provisioner()

        config = PipelineConfiguration(
            nodes=[_make_node(node_type="transcode-video", alias="transcode_video")],
            edges=[],
        )
        node_packages = {"transcode-video": "s3://bucket/transcode-video/package.zip"}

        # Must not raise; no new params passed
        result = provisioner.provision_pipeline(
            pipeline_id="pipe-legacy",
            tenant_id="tenant-A",
            caller_tenant_id="tenant-A",
            configuration=config,
            event_bus_name="bus",
            node_packages=node_packages,
        )

        assert "transcode_video" in result.lambda_arns

        call_kwargs = provisioner._lambda.create_function.call_args[1]
        # Default runtime must be python3.13
        assert call_kwargs["Runtime"] == "python3.13"
        # No layers passed → Layers key should be absent
        assert "Layers" not in call_kwargs

    def test_layer_arns_resolver_receives_resolved_runtime(self):
        """layer_arns_resolver must be called with the per-node-type runtime."""
        provisioner = self._setup_provisioner()
        received_runtimes: list[str] = []

        def recording_resolver(runtime: str) -> list[str]:
            received_runtimes.append(runtime)
            return []

        config = PipelineConfiguration(
            nodes=[_make_node(node_type="py-node", alias="py_node")],
            edges=[],
        )
        provisioner.provision_pipeline(
            pipeline_id="pipe-resolver-test",
            tenant_id="t",
            caller_tenant_id="t",
            configuration=config,
            event_bus_name="bus",
            node_packages={"py-node": "s3://b/k.zip"},
            node_runtimes={"py-node": "python3.13"},
            layer_arns_resolver=recording_resolver,
        )

        assert received_runtimes == ["python3.13"]


# ---------------------------------------------------------------------------
# NodeRuntime enum (Part 3.1)
# ---------------------------------------------------------------------------


class TestNodeRuntime:
    def test_python_values(self):
        from domain.models import NodeRuntime

        assert NodeRuntime.PYTHON_3_13.value == "python3.13"
        assert NodeRuntime.PYTHON_3_13.is_python is True
        assert NodeRuntime.PYTHON_3_13.is_nodejs is False

    def test_nodejs_values(self):
        from domain.models import NodeRuntime

        assert NodeRuntime.NODEJS_24.value == "nodejs24.x"
        assert NodeRuntime.NODEJS_24.is_python is False
        assert NodeRuntime.NODEJS_24.is_nodejs is True

    def test_str_comparison(self):
        """NodeRuntime members compare equal to their string values (StrEnum)."""
        from domain.models import NodeRuntime

        assert NodeRuntime.PYTHON_3_13 == "python3.13"
        assert NodeRuntime.NODEJS_24 == "nodejs24.x"


# ---------------------------------------------------------------------------
# create_node_lambda — container (PackageType=Image) path
# ---------------------------------------------------------------------------


class TestCreateNodeLambdaContainer:
    """Container-packaged nodes provision as image functions from ECR."""

    _IMAGE_URI = (
        "123456789012.dkr.ecr.us-east-1.amazonaws.com/mlake-dev-pipeline-nodes"
        "@sha256:deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    )

    def test_creates_image_function_without_runtime_handler_layers(self):
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:img-fn"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:img-fn:1",
            "Version": "1",
        }

        node = _make_node(alias="office_to_pdf", node_type="office-to-pdf")
        arn = provisioner.create_node_lambda(
            pipeline_id="pipe-c1",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            packaging="container",
            image_uri=self._IMAGE_URI,
        )

        assert arn.endswith(":1")
        call_kwargs = provisioner._lambda.create_function.call_args[1]
        assert call_kwargs["PackageType"] == "Image"
        assert call_kwargs["Code"] == {"ImageUri": self._IMAGE_URI}
        # Image functions must NOT carry a zip Runtime/Handler/Layers.
        assert "Runtime" not in call_kwargs
        assert "Handler" not in call_kwargs
        assert "Layers" not in call_kwargs
        # Identity env vars are still injected.
        assert call_kwargs["Environment"]["Variables"]["PIPELINE_ID"] == "pipe-c1"

    def test_container_requires_image_uri(self):
        provisioner = _make_provisioner()
        node = _make_node(alias="bad", node_type="office-to-pdf")
        with pytest.raises(ValueError, match="requires an image_uri"):
            provisioner.create_node_lambda(
                pipeline_id="pipe-c2",
                node=node,
                role_arn="arn:aws:iam::123456789012:role/test-role",
                packaging="container",
            )

    def test_container_idempotent_conflict_updates_image(self):
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.update_function_code.return_value = {}
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:img-fn:2",
            "Version": "2",
        }

        node = _make_node(alias="td_thumb", node_type="3d-thumbnail")
        arn = provisioner.create_node_lambda(
            pipeline_id="pipe-c3",
            node=node,
            role_arn="arn:aws:iam::123456789012:role/test-role",
            packaging="container",
            image_uri=self._IMAGE_URI,
        )

        assert arn.endswith(":2")
        # Code update uses ImageUri, not S3Bucket/S3Key.
        code_kwargs = provisioner._lambda.update_function_code.call_args[1]
        assert code_kwargs["ImageUri"] == self._IMAGE_URI
        assert "S3Bucket" not in code_kwargs
        # Config update must not send Runtime/Layers for an image function.
        cfg_kwargs = provisioner._lambda.update_function_configuration.call_args[1]
        assert "Runtime" not in cfg_kwargs
        assert "Layers" not in cfg_kwargs
        assert cfg_kwargs["Environment"]["Variables"]["PIPELINE_ID"] == "pipe-c3"


# ---------------------------------------------------------------------------
# Step Functions execution logging (per-pipeline vended log group)
# ---------------------------------------------------------------------------
class TestSfnExecutionLogging:
    """The step-lifecycle ingest has no other source.

    Step Functions emits EXECUTION-level EventBridge events only; per-state
    transitions are observable exclusively through the execution history log
    stream. So the vended log group is the whole channel — and because Step
    Functions validates the logging destination during ``CreateStateMachine``,
    a mistake here is the one provisioning fault that can break every pipeline
    deploy rather than only observability. Hence the heavy emphasis below on
    degrading instead of raising.
    """

    _ROLE = "arn:aws:iam::123456789012:role/test-role"
    _ASL = {"StartAt": "S", "States": {"S": {"Type": "Pass", "End": True}}}

    def _created(self, provisioner: PipelineProvisioner) -> None:
        provisioner._sfn.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:sm"
        }

    # -- log group name -------------------------------------------------

    def test_group_name_carries_tenant_and_pipeline(self):
        provisioner = _make_provisioner()
        name = provisioner.sfn_log_group_name("tenant-a", "pipe-001")
        assert name == ("/aws/vendedlogs/states/mlake-dev-pipe/tenant/tenant-a/pipeline/pipe-001")

    def test_group_name_is_distinct_per_pipeline(self):
        provisioner = _make_provisioner()
        assert provisioner.sfn_log_group_name("t", "p1") != provisioner.sfn_log_group_name(
            "t", "p2"
        )

    # -- group creation -------------------------------------------------

    def test_group_is_created_and_retained(self):
        provisioner = _make_provisioner(step_log_retention_days=14)
        arn = provisioner.ensure_sfn_log_group("tenant-a", "pipe-001")

        group = "/aws/vendedlogs/states/mlake-dev-pipe/tenant/tenant-a/pipeline/pipe-001"
        provisioner._logs.create_log_group.assert_called_once_with(logGroupName=group)
        provisioner._logs.put_retention_policy.assert_called_once_with(
            logGroupName=group, retentionInDays=14
        )
        # Step Functions requires the all-streams (":*") destination form.
        assert arn == f"arn:aws:logs:us-east-1:123456789012:log-group:{group}:*"

    def test_existing_group_is_reused(self):
        """A redeploy must reuse the group, not fail — it holds prior history."""
        provisioner = _make_provisioner(step_log_retention_days=30)
        provisioner._logs.create_log_group.side_effect = _make_client_error(
            "ResourceAlreadyExistsException"
        )
        assert provisioner.ensure_sfn_log_group("tenant-a", "pipe-001")
        provisioner._logs.put_retention_policy.assert_called_once()

    def test_zero_retention_leaves_the_group_unbounded(self):
        provisioner = _make_provisioner(step_log_retention_days=0)
        assert provisioner.ensure_sfn_log_group("tenant-a", "pipe-001")
        provisioner._logs.put_retention_policy.assert_not_called()

    def test_retention_failure_keeps_logging_enabled(self):
        """Retention is operational; the group still exists and is usable."""
        provisioner = _make_provisioner(step_log_retention_days=30)
        provisioner._logs.put_retention_policy.side_effect = _make_client_error(
            "ThrottlingException"
        )
        assert provisioner.ensure_sfn_log_group("tenant-a", "pipe-001")

    def test_group_creation_failure_disables_logging_instead_of_raising(self):
        """THE blast-radius test.

        If the group cannot be created, pointing the state machine at it would
        fail CreateStateMachine and take down the deploy. Returning no
        destination means the state machine is created without logging.
        """
        provisioner = _make_provisioner()
        provisioner._logs.create_log_group.side_effect = _make_client_error("AccessDeniedException")
        assert provisioner.ensure_sfn_log_group("tenant-a", "pipe-001") == ""

    def test_disabled_switch_creates_nothing(self):
        provisioner = _make_provisioner(sfn_logging_enabled=False)
        assert provisioner.ensure_sfn_log_group("tenant-a", "pipe-001") == ""
        provisioner._logs.create_log_group.assert_not_called()

    # -- logging configuration on the state machine ----------------------

    def test_create_attaches_level_all_without_execution_data(self):
        provisioner = _make_provisioner()
        self._created(provisioner)
        provisioner.create_sfn_state_machine(
            "pipe-001", self._ASL, self._ROLE, log_group_arn="arn:log-group:g:*"
        )
        cfg = provisioner._sfn.create_state_machine.call_args.kwargs["loggingConfiguration"]
        # ALL is required: any narrower level omits the per-state entered/exited
        # events the lifecycle ingest reads.
        assert cfg["level"] == "ALL"
        # Execution data is state input/output — asset metadata and resolved node
        # config. The middleware already persists those to a tenant-scoped S3
        # prefix with secrets replaced by references; duplicating them into
        # CloudWatch would be unredacted and unscoped.
        assert cfg["includeExecutionData"] is False
        assert cfg["destinations"] == [
            {"cloudWatchLogsLogGroup": {"logGroupArn": "arn:log-group:g:*"}}
        ]

    def test_create_without_a_destination_omits_the_key_entirely(self):
        """Not an empty config — SFN rejects a destination-less configuration."""
        provisioner = _make_provisioner()
        self._created(provisioner)
        provisioner.create_sfn_state_machine("pipe-001", self._ASL, self._ROLE)
        assert "loggingConfiguration" not in provisioner._sfn.create_state_machine.call_args.kwargs

    def test_already_exists_update_carries_the_logging_config(self):
        provisioner = _make_provisioner()
        provisioner._sfn.create_state_machine.side_effect = _make_client_error(
            "StateMachineAlreadyExists"
        )
        provisioner.create_sfn_state_machine(
            "pipe-001", self._ASL, self._ROLE, log_group_arn="arn:log-group:g:*"
        )
        assert "loggingConfiguration" in provisioner._sfn.update_state_machine.call_args.kwargs

    def test_update_state_machine_passes_the_destination(self):
        provisioner = _make_provisioner()
        provisioner.update_state_machine("sm-arn", self._ASL, log_group_arn="arn:log-group:g:*")
        assert "loggingConfiguration" in provisioner._sfn.update_state_machine.call_args.kwargs

    def test_update_without_a_destination_does_not_clear_logging(self):
        """Omitting the key is a no-op; sending an empty one would disable it."""
        provisioner = _make_provisioner()
        provisioner.update_state_machine("sm-arn", self._ASL)
        assert "loggingConfiguration" not in provisioner._sfn.update_state_machine.call_args.kwargs

    def test_ensure_logging_reconciles_an_unchanged_definition(self):
        """The definition-unchanged redeploy branch skips UpdateStateMachine.

        Without this call a state machine deployed before logging existed would
        never acquire it.
        """
        provisioner = _make_provisioner()
        assert provisioner.ensure_state_machine_logging("sm-arn", "arn:log-group:g:*") is True
        kwargs = provisioner._sfn.update_state_machine.call_args.kwargs
        assert kwargs["stateMachineArn"] == "sm-arn"
        assert "definition" not in kwargs

    def test_ensure_logging_failure_is_swallowed(self):
        provisioner = _make_provisioner()
        provisioner._sfn.update_state_machine.side_effect = _make_client_error(
            "InvalidLoggingConfiguration"
        )
        assert provisioner.ensure_state_machine_logging("sm-arn", "arn:log-group:g:*") is False

    # -- subscription filter --------------------------------------------

    def test_subscription_upserts_on_a_stable_filter_name(self):
        provisioner = _make_provisioner(sfn_events_ingest_arn="arn:aws:lambda:::function:ingest")
        assert provisioner.ensure_sfn_log_subscription("/aws/vendedlogs/states/g") is True
        kwargs = provisioner._logs.put_subscription_filter.call_args.kwargs
        # A stable name makes redeploys an upsert; CloudWatch allows at most two
        # filters per log group, so a per-deploy name would break the 3rd deploy.
        assert kwargs["filterName"] == "step-lifecycle-ingest"
        assert kwargs["destinationArn"] == "arn:aws:lambda:::function:ingest"

    def test_subscription_pattern_keeps_only_mapped_event_types(self):
        provisioner = _make_provisioner(sfn_events_ingest_arn="arn:fn")
        provisioner.ensure_sfn_log_subscription("/aws/vendedlogs/states/g")
        pattern = provisioner._logs.put_subscription_filter.call_args.kwargs["filterPattern"]
        for kept in (
            "Task*",
            "Map*",
            "Choice*",
            "Wait*",
            "Parallel*",
            # Pass/Succeed/Fail get step rows from the history fill; without
            # their events Playback coverage is stuck at partial.
            "Pass*",
            "Succeed*",
            "Fail*",
            "Execution*",
        ):
            assert kept in pattern
        # Level ALL emits several LambdaFunction* events per task that the
        # consumer discards; CloudWatch bills delivery by the byte, so they are
        # dropped at the source rather than paid for and thrown away.
        assert "LambdaFunction" not in pattern

    def test_no_destination_means_no_subscription(self):
        provisioner = _make_provisioner()
        assert provisioner.ensure_sfn_log_subscription("/aws/vendedlogs/states/g") is False
        provisioner._logs.put_subscription_filter.assert_not_called()

    def test_subscription_failure_does_not_raise(self):
        provisioner = _make_provisioner(sfn_events_ingest_arn="arn:fn")
        provisioner._logs.put_subscription_filter.side_effect = _make_client_error(
            "LimitExceededException"
        )
        assert provisioner.ensure_sfn_log_subscription("/aws/vendedlogs/states/g") is False

    def test_subscription_connection_failure_does_not_raise(self):
        """A BotoCoreError (no response at all) is as best-effort as a rejection."""
        from botocore.exceptions import EndpointConnectionError

        provisioner = _make_provisioner(sfn_events_ingest_arn="arn:fn")
        provisioner._logs.put_subscription_filter.side_effect = EndpointConnectionError(
            endpoint_url="https://logs.example"
        )
        assert provisioner.ensure_sfn_log_subscription("/aws/vendedlogs/states/g") is False

    # -- teardown --------------------------------------------------------

    def test_deleting_the_group_needs_no_separate_filter_teardown(self):
        provisioner = _make_provisioner()
        provisioner.delete_sfn_log_group("/aws/vendedlogs/states/g")
        provisioner._logs.delete_log_group.assert_called_once_with(
            logGroupName="/aws/vendedlogs/states/g"
        )
        provisioner._logs.delete_subscription_filter.assert_not_called()

    def test_deleting_an_absent_group_is_a_no_op(self):
        provisioner = _make_provisioner()
        provisioner._logs.delete_log_group.side_effect = _make_client_error(
            "ResourceNotFoundException"
        )
        provisioner.delete_sfn_log_group("/aws/vendedlogs/states/g")

    def test_empty_name_never_calls_cloudwatch(self):
        provisioner = _make_provisioner()
        provisioner.delete_sfn_log_group("")
        provisioner._logs.delete_log_group.assert_not_called()

    def test_deprovision_deletes_the_group_after_the_state_machine(self):
        provisioner = _make_provisioner()
        resources = ProvisionedResources(
            sfn_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
            sfn_log_group="/aws/vendedlogs/states/g",
        )
        provisioner.deprovision_pipeline("pipe-001", resources)
        provisioner._logs.delete_log_group.assert_called_once_with(
            logGroupName="/aws/vendedlogs/states/g"
        )

    # -- role permissions ------------------------------------------------

    def test_pipeline_role_can_deliver_logs(self):
        """SFN delivers history via the Logs delivery API as the SM's role.

        None of these actions support resource-level permissions, so they live
        in their own "*" statement — kept separate so the wildcard cannot drift
        onto the scopable grants.
        """
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/r"}
        }
        provisioner.create_iam_role("pipe-001", "r", tenant_id="tenant-a", state=None)

        policy = json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        delivery = next(s for s in policy["Statement"] if s["Sid"] == "StateMachineLogDelivery")
        assert delivery["Resource"] == "*"
        assert "logs:CreateLogDelivery" in delivery["Action"]
        assert "logs:PutResourcePolicy" in delivery["Action"]
        # Every logs: action lives in that one statement, so the wildcard it
        # needs cannot become the scope for anything else log-related.
        for statement in policy["Statement"]:
            if statement["Sid"] == "StateMachineLogDelivery":
                continue
            actions = statement["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            assert not [a for a in actions if a.startswith("logs:")]


# ---------------------------------------------------------------------------
# Rekognition statements — face nodes only, resource-scoped
# ---------------------------------------------------------------------------


class TestRekognitionStatements:
    """Face APIs are attached only for pipelines that contain a face node, and
    the resource patterns are what carry the isolation.

    The per-pipeline role name carries the pipeline id, so "not attached" here is
    a genuinely absent grant rather than an unexercised code path.
    """

    @staticmethod
    def _policy(node_types) -> dict:
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", node_types=node_types, state=None)
        return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    @staticmethod
    def _rekognition_sids(policy: dict) -> set[str]:
        return {
            stmt["Sid"]
            for stmt in policy["Statement"]
            if any("rekognition:" in action for action in stmt.get("Action", []))
        }

    def test_no_rekognition_for_a_pipeline_without_face_nodes(self):
        assert self._rekognition_sids(self._policy({"s3-copy", "mediaconvert-submit"})) == set()

    def test_no_rekognition_when_node_types_are_unknown(self):
        """Withholding on "unknown" is the point: a caller that cannot name the
        pipeline's nodes has not established that it needs face APIs, and
        defaulting to granting them would make the gate decorative."""
        assert self._rekognition_sids(self._policy(None)) == set()
        assert self._rekognition_sids(self._policy(set())) == set()

    def test_a_single_face_node_attaches_both_statements(self):
        sids = self._rekognition_sids(self._policy({"s3-copy", "face-detect"}))
        # With a tenant (every role has one) the tenant's own transient collections too.
        assert sids == {
            "RekognitionDetection",
            "RekognitionTransientCollections",
            "RekognitionTenantTransientCollections",
        }

    def test_detection_actions_carry_no_collection_resource(self):
        """DetectFaces / RecognizeCelebrities accept an image and return analysis;
        there is no collection, so "*" is the only expressible scope. Isolated in
        its own statement so the "*" cannot drift onto the collection actions."""
        sids = _statements_by_sid(self._policy({"face-detect"}))
        stmt = sids["RekognitionDetection"]
        assert stmt["Resource"] == "*"
        assert set(stmt["Action"]) == {
            "rekognition:DetectFaces",
            "rekognition:DetectLabels",
            "rekognition:RecognizeCelebrities",
        }

    def test_index_faces_is_scoped_to_transient_collections_only(self):
        """The one boundary that is real today: no pipeline role may write face
        vectors to a tenant collection. A transient collection lives and dies
        inside one execution, so vectors there are not persistent biometrics."""
        sids = _statements_by_sid(self._policy({"face-cluster"}))
        stmt = sids["RekognitionTransientCollections"]
        assert "rekognition:IndexFaces" in stmt["Action"]
        assert stmt["Resource"].endswith("-transient-*")
        assert "-t-*" not in stmt["Resource"]

    def test_no_statement_reaches_a_tenant_collection(self):
        """Face-suggest 1.1.0 asks the Entity Service
        (POST /entities/identify) instead of calling Rekognition, so the pipeline
        role holds NOTHING on ``…-t-*`` — not even the read it used to. The read grant
        had promised per-call session narrowing that was never built."""
        sids = _statements_by_sid(self._policy({"face-suggest", "face-resolve", "face-cluster"}))
        assert "RekognitionTenantCollectionRead" not in sids
        for sid, stmt in sids.items():
            if not sid.startswith("Rekognition"):
                continue
            assert "-t-" not in str(stmt.get("Resource", "")), sid

    def test_no_statement_anywhere_grants_delete_faces(self):
        """Erasure is the erasure worker's, under its own CDK-defined role."""
        policy = self._policy({"face-resolve", "face-suggest", "face-cluster"})
        for stmt in policy["Statement"]:
            assert "rekognition:DeleteFaces" not in stmt.get("Action", [])

    def test_the_transient_and_tenant_patterns_are_disjoint(self):
        """The ``t-`` INFIX is what makes this true rather than merely asserted.

        ``…-t-*`` requires a ``-`` immediately after the ``t``; ``…-transient-…``
        has ``r`` there. Without the infix, ``…-t*`` would match every transient
        collection too and the read pattern would silently cover the write
        namespace — which is exactly the defect in the earlier
        ``collection/{prefix}-{env}-*`` scoping.
        """
        import fnmatch

        sids = _statements_by_sid(self._policy({"face-suggest", "face-cluster"}))
        transient_pattern = sids["RekognitionTransientCollections"]["Resource"]

        base, _, transient_glob = transient_pattern.rpartition("/")
        deployment = transient_glob.removesuffix("transient-*")
        a_transient = f"{base}/{deployment}transient-exec-123"
        a_tenant = f"{base}/{deployment}t-acme-a1b2c3d4"
        a_custom = f"{base}/{deployment}t-acme-a1b2c3d4-newsroom"

        assert fnmatch.fnmatch(a_transient, transient_pattern)
        # The one collection grant a pipeline role still has never reaches a tenant
        # collection — default or custom.
        assert not fnmatch.fnmatch(a_tenant, transient_pattern)
        assert not fnmatch.fnmatch(a_custom, transient_pattern)

    @staticmethod
    def _tenant_policy(node_types, tenant_id) -> dict:
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role(
            "pipe-001", tenant_id=tenant_id, node_types=node_types, state=None
        )
        return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    def test_entities_owned_transient_collections_name_only_the_roles_tenant(self):
        """person-faces tenant A's pipeline role reaches only A's ft- collections."""
        from shared_utilities.identity_features import tenant_hash8

        sids = _statements_by_sid(self._tenant_policy({"face-cluster"}, "tenant-a"))
        stmt = sids["RekognitionTenantTransientCollections"]
        resources = stmt["Resource"]
        assert all(f"-{tenant_hash8('tenant-a')}-*" in r for r in resources)
        assert not any(tenant_hash8("tenant-b") in r for r in resources)
        assert {r.rsplit("/", 1)[1].split("-ft-")[1].split("-")[0] for r in resources} == {
            "hour",
            "run",
        }
        assert "rekognition:CreateCollection" not in stmt["Action"]
        assert "rekognition:DeleteCollection" not in stmt["Action"]

    def test_no_tenant_scoped_statement_without_a_tenant(self):
        # A role cannot be created without a tenant any more (PipelineRoleScopeError),
        # so the statement builder is asked directly.
        statements = _make_provisioner()._build_rekognition_statements({"face-cluster"}, None)
        assert "RekognitionTenantTransientCollections" not in {s["Sid"] for s in statements}

    def test_both_collection_patterns_are_deployment_scoped(self):
        """Several deployments can share one AWS account; an unscoped collection
        pattern would let one deployment's pipelines read another's biometrics."""
        provisioner = _make_provisioner()
        deployment = f"{provisioner._resource_prefix}-{provisioner._environment}-"
        sids = _statements_by_sid(self._policy({"face-suggest", "face-cluster"}))
        assert f"collection/{deployment}" in sids["RekognitionTransientCollections"]["Resource"]

    @pytest.mark.parametrize(
        "node_type",
        ["face-plan", "face-detect", "face-cluster", "face-name", "face-suggest", "face-resolve"],
    )
    def test_every_face_node_triggers_the_grant(self, node_type):
        # A prefix match rather than an explicit list: the list of face nodes is
        # in the node catalog, and a new one arriving without its grant would fail
        # at runtime with an AccessDenied pointing at IAM rather than the omission.
        assert self._rekognition_sids(self._policy({node_type}))

    @pytest.mark.parametrize("node_type", ["facet-extract", "interface-agent", "faceless"])
    def test_a_node_merely_starting_with_face_letters_does_not_qualify(self, node_type):
        """The marker is the ``face-`` prefix including the hyphen. ``faceless``
        would qualify under a bare ``face`` check."""
        assert self._rekognition_sids(self._policy({node_type})) == set()


# ---------------------------------------------------------------------------
# AgentCore Web Search — the web search node types only, one action on one ARN
# ---------------------------------------------------------------------------


class TestWebSearchStatements:
    """``bedrock-agentcore:InvokeWebSearch`` is attached only for a pipeline that
    contains one of the exact node types ``web-search`` / ``classify-entities-web``,
    and only on the
    managed ``tool/web-search.v1`` in the provisioner's Region."""

    @staticmethod
    def _provisioner_and_policy(node_types, **overrides) -> tuple[PipelineProvisioner, dict]:
        provisioner = _make_provisioner(**overrides)
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id="t-1", node_types=node_types, state=None)
        policy = json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        return provisioner, policy

    @classmethod
    def _policy(cls, node_types) -> dict:
        return cls._provisioner_and_policy(node_types)[1]

    @staticmethod
    def _web_search_statements(policy: dict) -> list[dict]:
        def actions(stmt: dict) -> list[str]:
            raw = stmt.get("Action", [])
            return [raw] if isinstance(raw, str) else raw

        # Matched on the action, not the service prefix: the role also carries
        # bedrock-agentcore:InvokeAgentRuntime in InvokeAgentCoreRuntime.
        return [
            stmt
            for stmt in policy["Statement"]
            if "bedrock-agentcore:InvokeWebSearch" in actions(stmt)
        ]

    @pytest.mark.parametrize("node", ["web-search", "classify-entities-web"])
    def test_granted_when_the_pipeline_contains_the_node(self, node):
        sids = _statements_by_sid(self._policy({"s3-copy", node}))
        assert "AgentCoreWebSearch" in sids

    @pytest.mark.parametrize(
        "node_types",
        [
            None,
            set(),
            {"collect-entities"},
            {"classify-entities-web-x"},
            {"classify-entities"},
            {"web-search-x"},
            {"web"},
        ],
    )
    def test_absent_for_unknown_other_or_look_alike_nodes(self, node_types):
        """``None`` withholds on unknown; a look-alike name does not qualify
        because the gate is exact membership, never a prefix."""
        policy = self._policy(node_types)
        assert "AgentCoreWebSearch" not in _statements_by_sid(policy)
        assert self._web_search_statements(policy) == []

    def test_one_action_on_the_exact_tool_arn_of_the_provisioner_region(self):
        provisioner, policy = self._provisioner_and_policy(
            {"classify-entities-web"}, region="eu-west-1"
        )
        stmt = _statements_by_sid(policy)["AgentCoreWebSearch"]
        assert stmt["Effect"] == "Allow"
        assert stmt["Action"] == ["bedrock-agentcore:InvokeWebSearch"]
        assert stmt["Resource"] == (
            f"arn:aws:bedrock-agentcore:{provisioner._region}:aws:tool/web-search.v1"
        )
        assert provisioner._region == "eu-west-1"
        assert "Condition" not in stmt

    def test_no_wildcard_action_and_no_second_statement_carries_it(self):
        policy = self._policy({"classify-entities-web"})
        statements = self._web_search_statements(policy)
        assert [stmt["Sid"] for stmt in statements] == ["AgentCoreWebSearch"]
        for action in statements[0]["Action"]:
            assert "*" not in action

    def test_coexists_with_the_rekognition_statements(self):
        sids = _statements_by_sid(self._policy({"face-detect", "classify-entities-web"}))
        assert {
            "RekognitionDetection",
            "RekognitionTransientCollections",
            "AgentCoreWebSearch",
        } <= set(sids)
        assert sids["RekognitionDetection"]["Action"] == [
            "rekognition:DetectFaces",
            "rekognition:DetectLabels",
            "rekognition:RecognizeCelebrities",
        ]


class TestUpdateLambdaConfigurationWaitsForAnInFlightUpdate:
    """`update_lambda_configuration` must not race a concurrent code update.

    `_provision_lambdas_parallel` submits `lambdas_to_update_code` and
    `lambdas_to_update_config` to the SAME executor, so a node whose code AND environment
    both changed has two futures mutating one function. Lambda rejects the second with
    `ResourceConflictException` while `LastUpdateStatus` is `InProgress`.

    Observed for real: flipping `emit_asr_derivative` on a pipeline whose node packages had
    also been rebuilt failed three consecutive deploys with "An update is in progress for
    resource: ...-audio_normalize". The retry wrapper did not rescue it — the conflict
    outlives the attempts — so the waiter is the fix, matching every other mutating path in
    the provisioner.
    """

    def test_the_waiter_runs_before_the_configuration_call(self):
        provisioner = _make_provisioner()
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }

        order: list[str] = []
        waiter = provisioner._lambda.get_waiter.return_value
        waiter.wait.side_effect = lambda **_kwargs: order.append("wait")
        provisioner._lambda.update_function_configuration.side_effect = lambda **_kwargs: (
            order.append("update") or {}
        )

        provisioner.update_lambda_configuration(
            "pipe-001", _make_node(), environment={"FOO": "bar"}
        )

        assert order == ["wait", "update"], (
            "the configuration update must be preceded by the function_updated waiter, or "
            "it races a concurrent code update on the same function"
        )
        provisioner._lambda.get_waiter.assert_called_with("function_updated_v2")

    def test_the_waiter_targets_the_same_function_being_updated(self):
        provisioner = _make_provisioner()
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }

        provisioner.update_lambda_configuration(
            "pipe-001", _make_node(), environment={"FOO": "bar"}
        )

        waited = provisioner._lambda.get_waiter.return_value.wait.call_args[1]["FunctionName"]
        updated = provisioner._lambda.update_function_configuration.call_args[1]["FunctionName"]
        assert waited == updated


class TestUpdateLambdaConfigurationAbsorbsAConflict:
    """A conflict that appears AFTER the pre-wait must be waited out, not raised.

    The pre-wait alone was measured insufficient: deploys still failed because the waiter
    returned while the function was settled and a tier-2 version publish began in the gap
    before the configuration call. The function's version list showed a new version
    published within seconds of each failure, and the caller's retry wrapper backs off only
    ~1.5 s per attempt for three attempts — a publish outlives that.
    """

    def test_a_conflict_is_waited_out_and_the_update_retried(self):
        provisioner = _make_provisioner()
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }
        # Conflict once, then succeed.
        provisioner._lambda.update_function_configuration.side_effect = [
            _make_client_error("ResourceConflictException"),
            {},
        ]

        provisioner.update_lambda_configuration(
            "pipe-001", _make_node(), environment={"FOO": "bar"}
        )

        assert provisioner._lambda.update_function_configuration.call_count == 2
        # Once before the first attempt, once after the conflict.
        assert provisioner._lambda.get_waiter.return_value.wait.call_count == 2

    def test_a_persistent_conflict_eventually_raises(self):
        """Bounded — a genuinely stuck function must fail loudly, not loop."""
        provisioner = _make_provisioner()
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }
        provisioner._lambda.update_function_configuration.side_effect = _make_client_error(
            "ResourceConflictException"
        )

        with pytest.raises(ClientError):
            provisioner.update_lambda_configuration(
                "pipe-001", _make_node(), environment={"FOO": "bar"}
            )

    def test_a_different_client_error_is_not_swallowed(self):
        """Only the conflict is absorbed; anything else is the caller's to see."""
        provisioner = _make_provisioner()
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing"
            }
        }
        provisioner._lambda.update_function_configuration.side_effect = _make_client_error(
            "InvalidParameterValueException"
        )

        with pytest.raises(ClientError):
            provisioner.update_lambda_configuration(
                "pipe-001", _make_node(), environment={"FOO": "bar"}
            )
        assert provisioner._lambda.update_function_configuration.call_count == 1


# ---------------------------------------------------------------------------
# Rules as first-class resources (story A2-2)
# ---------------------------------------------------------------------------


class TestMultiRuleTriggers:
    def _provisioner_with_rules(self):
        from domain.models import TriggerConfig, TriggerRuleSpec

        p = _make_provisioner()
        p._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/q"}
        p._sqs.get_queue_attributes.return_value = {
            "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123456789012:q"}
        }
        p._events.put_rule.side_effect = lambda **kw: {
            "RuleArn": f"arn:aws:events:us-east-1:123456789012:rule/bus/{kw['Name']}"
        }
        compound = TriggerConfig(
            trigger_type="eventbridge",
            rules=[
                TriggerRuleSpec(rule_id="proxy", event_pattern={"source": ["media-lake.assets"]}),
                TriggerRuleSpec(
                    rule_id="diarization", event_pattern={"source": ["media-lake.assets"]}
                ),
            ],
        )
        legacy = TriggerConfig(trigger_type="eventbridge", event_pattern={"source": ["x"]})
        return p, [compound, legacy]

    def test_one_rule_per_spec_grouped_by_trigger(self):
        p, triggers = self._provisioner_with_rules()
        res = p.create_trigger_resources(
            "pipe-001", triggers=triggers, event_bus_name="bus", sfn_arn=""
        )
        assert len(res.rule_arns) == 3
        assert [len(g) for g in res.rule_arns_by_trigger] == [2, 1]
        names = [
            kw["Name"] for _, kw in [(c.args, c.kwargs) for c in p._events.put_rule.call_args_list]
        ]
        # Condition ids are part of the NAME; the legacy trigger keeps the bare index.
        assert names[0].endswith("-0-proxy")
        assert names[1].endswith("-0-diarization")
        assert names[2].endswith("-1")
        assert all(len(n) <= 64 for n in names)

    def test_rule_names_are_stable_across_condition_reorder(self):
        """Adding/removing a condition touches exactly that rule, never renumbers."""
        p, _ = self._provisioner_with_rules()
        a = p._pipeline_rule_name("pipe-001", 0, "proxy")
        b = p._pipeline_rule_name("pipe-001", 0, "diarization")
        assert a != b
        assert p._pipeline_rule_name("pipe-001", 0, "proxy") == a

    def test_queue_policy_covers_every_rule(self):
        p, triggers = self._provisioner_with_rules()
        p.create_trigger_resources("pipe-001", triggers=triggers, event_bus_name="bus", sfn_arn="")
        policy = json.loads(p._sqs.set_queue_attributes.call_args.kwargs["Attributes"]["Policy"])
        source_arns = policy["Statement"][0]["Condition"]["ArnEquals"]["aws:SourceArn"]
        source_arns = source_arns if isinstance(source_arns, list) else [source_arns]
        assert len(source_arns) == 3


class TestCallerIdentityTagConvergence:
    """The signed-identity binding tags on an existing role (shared tenant trigger role).

    Observed live on a fleet redeploy: every pipeline of the tenant converged the one
    trigger role at once, IAM answered ``ConcurrentModification`` to one TagRole and
    that pipeline's deploy failed.
    """

    WANT = {
        "TenantId": "t-1",
        "media_lake_resource_prefix": "mlake",
        "media_lake_env": "dev",
    }

    @staticmethod
    def _with_tags(provisioner, tags):
        pager = MagicMock()
        pager.paginate.return_value = [{"Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}]
        provisioner._iam.get_paginator.return_value = pager

    def test_tags_already_present_are_not_rewritten(self):
        provisioner = _make_provisioner()
        self._with_tags(provisioner, {**self.WANT, "ManagedBy": "PipelineProvisioner"})
        provisioner._converge_caller_identity_tags("role-x", "t-1")
        provisioner._iam.tag_role.assert_not_called()

    def test_missing_tags_are_written(self):
        provisioner = _make_provisioner()
        self._with_tags(provisioner, {"TenantId": "t-1"})
        provisioner._converge_caller_identity_tags("role-x", "t-1")
        written = provisioner._iam.tag_role.call_args.kwargs
        assert written["RoleName"] == "role-x"
        assert {t["Key"]: t["Value"] for t in written["Tags"]} == self.WANT

    def test_a_concurrent_modification_is_retried(self, monkeypatch):
        import infra.provisioner as provisioner_module

        monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
        provisioner = _make_provisioner()
        self._with_tags(provisioner, {})
        provisioner._iam.tag_role.side_effect = [
            ClientError({"Error": {"Code": "ConcurrentModification"}}, "TagRole"),
            {},
        ]
        provisioner._converge_caller_identity_tags("role-x", "t-1")
        assert provisioner._iam.tag_role.call_count == 2

    def test_any_other_iam_error_is_raised(self):
        provisioner = _make_provisioner()
        self._with_tags(provisioner, {})
        provisioner._iam.tag_role.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "TagRole"
        )
        with pytest.raises(ClientError):
            provisioner._converge_caller_identity_tags("role-x", "t-1")

    def test_no_tenant_writes_nothing(self):
        provisioner = _make_provisioner()
        provisioner._converge_caller_identity_tags("role-x", None)
        provisioner._iam.get_paginator.assert_not_called()
        provisioner._iam.tag_role.assert_not_called()


class TestStepReplayPointerGrant:
    """Node roles read and advance THEIR tenant's replay pointers — nothing else."""

    @staticmethod
    def _policy(tenant_id):
        provisioner = _make_provisioner()
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner.create_iam_role("pipe-001", tenant_id=tenant_id, state=None)
        return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    def test_grant_is_get_and_update_on_the_tenants_pointer_partitions(self):
        stmt = _statements_by_sid(self._policy("t-42"))["StepReplayPointers"]
        assert stmt["Action"] == ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        assert stmt["Resource"].endswith(":table/mlake-dev-pipeline-executions")
        assert stmt["Condition"] == {
            "ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["TENANT#t-42#ENV#dev#ASSET#*"]}
        }

    def test_no_tenant_no_grant(self):
        # A role needs a tenant (PipelineRoleScopeError), so ask the builder directly.
        assert _make_provisioner()._replay_pointer_statements(None) == []


# ---------------------------------------------------------------------------
# SDK retry policy on runtime-created compute
# ---------------------------------------------------------------------------


class TestRuntimeComputeGetsTheSdkRetryPolicy:
    """Runtime-created functions carry the same retry policy as the CDK-managed ones.

    ``SdkRetryDefaults`` cannot reach functions the provisioner creates while the
    platform runs, so the provisioner adds ``AWS_RETRY_MODE`` / ``AWS_MAX_ATTEMPTS``
    itself (``shared_utilities.sdk_retry``), budgeted from each function's timeout.
    """

    def _create_node(self, provisioner, **kwargs):
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:f"
        }
        provisioner._lambda.publish_version.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:f:1",
            "Version": "1",
        }
        provisioner.create_node_lambda(
            pipeline_id="pipe-001",
            role_arn="arn:aws:iam::123456789012:role/r",
            s3_package_uri="s3://b/k.zip",
            **kwargs,
        )
        return provisioner._lambda.create_function.call_args.kwargs

    def test_a_long_node_gets_the_background_budget(self):
        kwargs = self._create_node(_make_provisioner(), node=_make_node(), timeout_s=900)
        env = kwargs["Environment"]["Variables"]
        assert kwargs["Timeout"] == 900
        assert (env["AWS_RETRY_MODE"], env["AWS_MAX_ATTEMPTS"]) == ("standard", "8")
        assert env["PIPELINE_ID"] == "pipe-001"

    def test_a_short_node_gets_the_in_request_budget(self):
        kwargs = self._create_node(_make_provisioner(), node=_make_node(), timeout_s=30)
        assert kwargs["Environment"]["Variables"]["AWS_MAX_ATTEMPTS"] == "4"

    def test_the_policy_wins_over_extra_env(self):
        kwargs = self._create_node(
            _make_provisioner(),
            node=_make_node(),
            timeout_s=900,
            extra_env={"AWS_MAX_ATTEMPTS": "1"},
        )
        assert kwargs["Environment"]["Variables"]["AWS_MAX_ATTEMPTS"] == "8"

    def test_the_trigger_lambda_gets_the_policy_on_create_and_update(self):
        provisioner = _make_provisioner()
        provisioner._lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"
        }
        args = {
            "function_name": "mlake-dev-pipe-x-trigger",
            "role_arn": "arn:aws:iam::123456789012:role/r",
            "code_bucket": "b",
            "code_key": "k",
            "layer_arns": [],
            "environment": {"A": "1"},
            "pipeline_id": "pipe-001",
        }
        provisioner._create_trigger_lambda(**args)
        env = provisioner._lambda.create_function.call_args.kwargs["Environment"]["Variables"]
        assert env == {"A": "1", "AWS_RETRY_MODE": "standard", "AWS_MAX_ATTEMPTS": "4"}

        provisioner._lambda.create_function.side_effect = _make_client_error(
            "ResourceConflictException"
        )
        provisioner._lambda.get_function.return_value = {
            "Configuration": {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:t"}
        }
        provisioner._wait_for_function_updated = lambda name: None
        provisioner._create_trigger_lambda(**args)
        cfg = provisioner._lambda.update_function_configuration.call_args.kwargs
        assert cfg["Environment"]["Variables"]["AWS_MAX_ATTEMPTS"] == "4"

    def test_an_env_only_update_keeps_the_policy_for_the_current_timeout(self):
        """The env replaces the whole environment; the budget comes from the live timeout."""
        provisioner = _make_provisioner()
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {
                "FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:existing",
                "Timeout": 900,
            }
        }
        provisioner.update_lambda_configuration(
            "pipe-001", _make_node(), environment={"FOO": "bar"}
        )
        env = provisioner._lambda.update_function_configuration.call_args.kwargs["Environment"][
            "Variables"
        ]
        assert env == {"FOO": "bar", "AWS_RETRY_MODE": "standard", "AWS_MAX_ATTEMPTS": "8"}

    def test_an_update_that_sets_the_timeout_budgets_from_it(self):
        provisioner = _make_provisioner()
        provisioner._lambda.update_function_configuration.return_value = {}
        provisioner._lambda.get_function.return_value = {
            "Configuration": {"FunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:e"}
        }
        provisioner.update_lambda_configuration(
            "pipe-001", _make_node(), environment={"FOO": "bar"}, timeout=30
        )
        cfg = provisioner._lambda.update_function_configuration.call_args.kwargs
        assert cfg["Environment"]["Variables"]["AWS_MAX_ATTEMPTS"] == "4"
