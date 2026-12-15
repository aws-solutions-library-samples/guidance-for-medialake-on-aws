"""Tests for SatellitePipelineProvisioner."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
    PipelineSettings,
)
from infra.satellite_pipeline_provisioner import SatellitePipelineProvisioner

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

PIPELINE_ID = "abcd1234-5678-9012-3456-789012345678"
SHORT_ID = "abcd1234"
TENANT_ID = "t-test-tenant"
SATELLITE_REGION = "eu-west-1"
SATELLITE_ACCOUNT = "222222222222"
# Naming inputs are constructor-injected (REQUIRED, no fallback); resources
# are named {resource_prefix}-{environment}-pipeline-{short_id}-{purpose}.
RESOURCE_PREFIX = "ml"
ENVIRONMENT = "test"
EVENT_BUS = "ml-dev-satellite-bus-222222222222-eu-west-1"
IO_BUCKET = "ml-dev-pipeline-io-222222222222-eu-west-1"


def _make_node(
    instance_id: str,
    node_type: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


def _make_configuration() -> PipelineConfiguration:
    return PipelineConfiguration(
        nodes=[
            _make_node("n_trigger1", "s3-trigger", "s3trigger", NodeCategory.TRIGGER),
            _make_node("n_extract1", "metadata-extract", "extract"),
            _make_node("n_ai1", "bedrock-invoke", "ainode", NodeCategory.CONTENT_ANALYSIS),
        ],
        edges=[
            EdgeConfig(
                id="e1",
                source="n_trigger1",
                source_handle="out",
                target="n_extract1",
                target_handle="in",
                data_type="any",
            ),
            EdgeConfig(
                id="e2",
                source="n_extract1",
                source_handle="out",
                target="n_ai1",
                target_handle="in",
                data_type="any",
            ),
        ],
        settings=PipelineSettings(),
    )


NODE_PACKAGES = {
    "metadata-extract": "s3://ml-dev-artifacts/nodes/metadata-extract/v1.0.0.zip",
    "bedrock-invoke": "s3://ml-dev-artifacts/nodes/bedrock-invoke/v1.0.0.zip",
}

LAMBDA_LAYERS = [
    "arn:aws:lambda:eu-west-1:222222222222:layer:ml-dev-shared-utilities:5",
]


@pytest.fixture()
def mock_clients():
    """Create mock boto3 clients for all AWS services."""
    return {
        "sqs": MagicMock(),
        "events": MagicMock(),
        "lambda_client": MagicMock(),
        "sfn": MagicMock(),
        "iam": MagicMock(),
    }


@pytest.fixture()
def provisioner(mock_clients):
    """Create a SatellitePipelineProvisioner with mocked clients."""
    p = SatellitePipelineProvisioner(
        satellite_region=SATELLITE_REGION,
        satellite_account_id=SATELLITE_ACCOUNT,
        resource_prefix=RESOURCE_PREFIX,
        environment=ENVIRONMENT,
    )
    p._sqs = mock_clients["sqs"]
    p._events = mock_clients["events"]
    p._lambda = mock_clients["lambda_client"]
    p._sfn = mock_clients["sfn"]
    p._iam = mock_clients["iam"]
    return p


def _setup_sqs_mocks(sqs_mock):
    """Configure SQS mock to return realistic queue URLs and ARNs."""
    call_count = {"n": 0}
    queue_data = [
        (
            f"https://sqs.{SATELLITE_REGION}.amazonaws.com/{SATELLITE_ACCOUNT}/ml-test-pipeline-{SHORT_ID}-dlq",
            f"arn:aws:sqs:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:ml-test-pipeline-{SHORT_ID}-dlq",
        ),
        (
            f"https://sqs.{SATELLITE_REGION}.amazonaws.com/{SATELLITE_ACCOUNT}/ml-test-pipeline-{SHORT_ID}-trigger",
            f"arn:aws:sqs:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:ml-test-pipeline-{SHORT_ID}-trigger",
        ),
    ]

    def create_queue_side_effect(**kwargs):
        idx = min(call_count["n"], len(queue_data) - 1)
        call_count["n"] += 1
        return {"QueueUrl": queue_data[idx][0]}

    def get_queue_attrs_side_effect(**kwargs):
        url = kwargs.get("QueueUrl", "")
        for qurl, qarn in queue_data:
            if qurl == url:
                return {"Attributes": {"QueueArn": qarn}}
        return {
            "Attributes": {
                "QueueArn": f"arn:aws:sqs:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:unknown"
            }
        }

    def get_queue_url_side_effect(**kwargs):
        name = kwargs.get("QueueName", "")
        for qurl, _qarn in queue_data:
            if name in qurl:
                return {"QueueUrl": qurl}
        return {
            "QueueUrl": f"https://sqs.{SATELLITE_REGION}.amazonaws.com/{SATELLITE_ACCOUNT}/{name}"
        }

    sqs_mock.create_queue.side_effect = create_queue_side_effect
    sqs_mock.get_queue_attributes.side_effect = get_queue_attrs_side_effect
    sqs_mock.get_queue_url.side_effect = get_queue_url_side_effect


def _setup_lambda_mocks(lambda_mock):
    """Configure Lambda mock for function creation."""
    call_count = {"n": 0}

    def create_function_side_effect(**kwargs):
        call_count["n"] += 1
        fn_name = kwargs.get("FunctionName", f"fn-{call_count['n']}")
        return {
            "FunctionArn": f"arn:aws:lambda:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:function:{fn_name}",
            "FunctionName": fn_name,
        }

    lambda_mock.create_function.side_effect = create_function_side_effect
    lambda_mock.get_function.return_value = {
        "Configuration": {
            "State": "Active",
            "FunctionArn": f"arn:aws:lambda:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:function:test",
        }
    }
    lambda_mock.create_event_source_mapping.return_value = {"UUID": "esm-uuid-12345"}


def _setup_sfn_mocks(sfn_mock):
    """Configure Step Functions mock."""
    sfn_mock.create_state_machine.return_value = {
        "stateMachineArn": f"arn:aws:states:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:stateMachine:ml-test-pipeline-{SHORT_ID}-sfn",
    }


def _setup_iam_mocks(iam_mock):
    """Configure IAM mock for role creation."""
    iam_mock.create_role.return_value = {
        "Role": {
            "Arn": f"arn:aws:iam::{SATELLITE_ACCOUNT}:role/ml-test-pipeline-{SHORT_ID}-role",
            "RoleName": f"ml-test-pipeline-{SHORT_ID}-role",
        }
    }


def _setup_all_mocks(mock_clients):
    """Configure all mocks for a successful provisioning run."""
    _setup_sqs_mocks(mock_clients["sqs"])
    _setup_lambda_mocks(mock_clients["lambda_client"])
    _setup_sfn_mocks(mock_clients["sfn"])
    _setup_iam_mocks(mock_clients["iam"])


class TestProvisionPipelineResources:
    """Test the full provision_pipeline_resources flow."""

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_provisions_all_resources(self, mock_sleep, provisioner, mock_clients):
        """All per-pipeline resources are created in the satellite region."""
        _setup_all_mocks(mock_clients)

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )

        # SQS: DLQ + trigger queue = 2 calls — and the REQUESTED names must
        # follow {prefix}-{env}-pipeline-{id8}-{suffix} (the mocks return
        # canned URLs regardless of input, so assert the request arguments).
        assert mock_clients["sqs"].create_queue.call_count == 2
        requested_queue_names = {
            call.kwargs["QueueName"] for call in mock_clients["sqs"].create_queue.call_args_list
        }
        assert requested_queue_names == {
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-pipeline-{SHORT_ID}-dlq",
            f"{RESOURCE_PREFIX}-{ENVIRONMENT}-pipeline-{SHORT_ID}-trigger",
        }

        # IAM role created
        assert mock_clients["iam"].create_role.call_count == 1

        # Lambdas: 2 node lambdas + 1 trigger lambda = 3
        assert mock_clients["lambda_client"].create_function.call_count == 3

        # SFN state machine created
        assert mock_clients["sfn"].create_state_machine.call_count == 1

        # EventBridge rule for execution status
        assert mock_clients["events"].put_rule.call_count == 1
        assert mock_clients["events"].put_targets.call_count == 1

        # Event source mapping (SQS → trigger Lambda)
        assert mock_clients["lambda_client"].create_event_source_mapping.call_count == 1

        # Verify result structure
        assert "sqsQueueUrl" in result
        assert "sqsQueueArn" in result
        assert "dlqUrl" in result
        assert "dlqArn" in result
        assert "stateMachineArn" in result
        assert "triggerLambdaArn" in result
        assert "nodeLambdaArns" in result
        assert "eventBridgeRuleName" in result
        assert "pipelineRoleArn" in result
        assert result["satelliteRegion"] == SATELLITE_REGION
        assert result["satelliteAccountId"] == SATELLITE_ACCOUNT
        assert result["pipelineIOBucket"] == IO_BUCKET

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_node_lambdas_skip_trigger_nodes(self, mock_sleep, provisioner, mock_clients):
        """Trigger nodes do not get Lambda functions — only non-trigger nodes."""
        _setup_all_mocks(mock_clients)

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )

        # 2 node lambdas (extract + ainode), trigger node skipped
        assert len(result["nodeLambdaArns"]) == 2
        assert "extract" in result["nodeLambdaArns"]
        assert "ainode" in result["nodeLambdaArns"]
        assert "s3trigger" not in result["nodeLambdaArns"]

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_node_lambdas_have_satellite_env_vars(self, mock_sleep, provisioner, mock_clients):
        """Node Lambdas are configured with SATELLITE_MODE and pipeline I/O bucket."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )

        # First create_function call is a node Lambda (extract)
        create_calls = mock_clients["lambda_client"].create_function.call_args_list
        # Find a node lambda call (not the trigger)
        node_call = None
        for call in create_calls:
            fn_name = call.kwargs.get("FunctionName", "")
            if "-node-" in fn_name:
                node_call = call
                break

        assert node_call is not None
        env_vars = node_call.kwargs["Environment"]["Variables"]

        assert env_vars["SATELLITE_MODE"] == "true"
        assert env_vars["PRIMARY_API_URL"] is not None
        assert env_vars["DEPLOYMENT_REGION"] == SATELLITE_REGION
        assert env_vars["DEPLOYMENT_ACCOUNT"] == SATELLITE_ACCOUNT
        assert env_vars["PIPELINE_IO_BUCKET"] == IO_BUCKET
        assert env_vars["EXECUTION_REGION"] == SATELLITE_REGION
        assert env_vars["PIPELINE_ID"] == PIPELINE_ID
        assert "NODE_INSTANCE_ID" in env_vars
        assert "NODE_TYPE" in env_vars
        assert "NODE_ALIAS" in env_vars

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_node_lambdas_use_local_layers(self, mock_sleep, provisioner, mock_clients):
        """Node Lambdas use local satellite Lambda layers."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )

        create_calls = mock_clients["lambda_client"].create_function.call_args_list
        node_call = None
        for call in create_calls:
            fn_name = call.kwargs.get("FunctionName", "")
            if "-node-" in fn_name:
                node_call = call
                break

        assert node_call is not None
        assert node_call.kwargs["Layers"] == LAMBDA_LAYERS

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_node_lambdas_use_satellite_artifacts(self, mock_sleep, provisioner, mock_clients):
        """Node Lambdas use code from the satellite artifact bucket."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )

        create_calls = mock_clients["lambda_client"].create_function.call_args_list
        node_call = None
        for call in create_calls:
            fn_name = call.kwargs.get("FunctionName", "")
            if "-node-" in fn_name:
                node_call = call
                break

        assert node_call is not None
        code = node_call.kwargs["Code"]
        assert code["S3Bucket"] == "ml-dev-artifacts"
        assert "nodes/" in code["S3Key"]

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_sfn_state_machine_created(self, mock_sleep, provisioner, mock_clients):
        """Step Functions state machine is created in the satellite region."""
        _setup_all_mocks(mock_clients)

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        sfn_call = mock_clients["sfn"].create_state_machine.call_args
        assert sfn_call.kwargs["name"] == f"ml-test-pipeline-{SHORT_ID}-sfn"
        assert sfn_call.kwargs["type"] == "STANDARD"
        assert result["stateMachineArn"].endswith(f"ml-test-pipeline-{SHORT_ID}-sfn")

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_trigger_lambda_has_sfn_arn(self, mock_sleep, provisioner, mock_clients):
        """Trigger Lambda is configured with STATE_MACHINE_ARN env var."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        create_calls = mock_clients["lambda_client"].create_function.call_args_list
        trigger_call = None
        for call in create_calls:
            fn_name = call.kwargs.get("FunctionName", "")
            if fn_name.endswith("-trigger"):
                trigger_call = call
                break

        assert trigger_call is not None
        env_vars = trigger_call.kwargs["Environment"]["Variables"]
        assert "STATE_MACHINE_ARN" in env_vars
        assert env_vars["SATELLITE_MODE"] == "true"
        assert env_vars["PIPELINE_ID"] == PIPELINE_ID

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_eventbridge_rule_for_execution_status(self, mock_sleep, provisioner, mock_clients):
        """EventBridge rule monitors SFN execution status changes."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        put_rule_call = mock_clients["events"].put_rule.call_args
        pattern = json.loads(put_rule_call.kwargs["EventPattern"])
        assert pattern["source"] == ["aws.states"]
        assert "Step Functions Execution Status Change" in pattern["detail-type"]
        assert "stateMachineArn" in pattern["detail"]

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_trigger_queue_has_redrive_policy(self, mock_sleep, provisioner, mock_clients):
        """Trigger queue is configured with a redrive policy to DLQ."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        # Second create_queue call is the trigger queue
        trigger_call = mock_clients["sqs"].create_queue.call_args_list[1]
        attrs = trigger_call.kwargs.get("Attributes", {})
        redrive = json.loads(attrs.get("RedrivePolicy", "{}"))

        assert redrive["maxReceiveCount"] == 3
        assert "dlq" in redrive["deadLetterTargetArn"].lower()


class _FakeResourceConflictException(Exception):
    """Fake exception to simulate Lambda ResourceConflictException."""


class _FakeEntityAlreadyExistsException(Exception):
    """Fake exception to simulate IAM EntityAlreadyExistsException."""


class _FakeStateMachineAlreadyExists(Exception):
    """Fake exception to simulate SFN StateMachineAlreadyExists."""


class TestIdempotency:
    """Test that operations are idempotent."""

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_node_lambda_already_exists_updates_config(self, mock_sleep, provisioner, mock_clients):
        """If node Lambda already exists, update its configuration."""
        _setup_sqs_mocks(mock_clients["sqs"])
        _setup_sfn_mocks(mock_clients["sfn"])
        _setup_iam_mocks(mock_clients["iam"])

        # First call (trigger lambda) succeeds, node lambdas conflict
        call_count = {"n": 0}

        def create_fn_side_effect(**kwargs):
            call_count["n"] += 1
            fn_name = kwargs.get("FunctionName", "")
            if "-node-" in fn_name:
                raise _FakeResourceConflictException("Function already exists")
            return {
                "FunctionArn": f"arn:aws:lambda:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:function:{fn_name}",
            }

        mock_clients["lambda_client"].create_function.side_effect = create_fn_side_effect
        mock_clients[
            "lambda_client"
        ].exceptions.ResourceConflictException = _FakeResourceConflictException
        mock_clients["lambda_client"].get_function.return_value = {
            "Configuration": {
                "State": "Active",
                "FunctionArn": f"arn:aws:lambda:{SATELLITE_REGION}:{SATELLITE_ACCOUNT}:function:test",
            }
        }
        mock_clients["lambda_client"].create_event_source_mapping.return_value = {
            "UUID": "esm-uuid-12345"
        }

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        # Should have called update_function_configuration for node lambdas
        assert mock_clients["lambda_client"].update_function_configuration.call_count == 2
        assert len(result["nodeLambdaArns"]) == 2

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_iam_role_already_exists(self, mock_sleep, provisioner, mock_clients):
        """If IAM role already exists, return its ARN without error."""
        _setup_sqs_mocks(mock_clients["sqs"])
        _setup_lambda_mocks(mock_clients["lambda_client"])
        _setup_sfn_mocks(mock_clients["sfn"])

        mock_clients[
            "iam"
        ].exceptions.EntityAlreadyExistsException = _FakeEntityAlreadyExistsException
        mock_clients["iam"].create_role.side_effect = _FakeEntityAlreadyExistsException(
            "Role already exists"
        )
        mock_clients["iam"].get_role.return_value = {
            "Role": {
                "Arn": f"arn:aws:iam::{SATELLITE_ACCOUNT}:role/ml-test-pipeline-{SHORT_ID}-role"
            }
        }

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        assert (
            result["pipelineRoleArn"]
            == f"arn:aws:iam::{SATELLITE_ACCOUNT}:role/ml-test-pipeline-{SHORT_ID}-role"
        )

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_sfn_already_exists_updates_definition(self, mock_sleep, provisioner, mock_clients):
        """If SFN state machine already exists, update its definition."""
        _setup_sqs_mocks(mock_clients["sqs"])
        _setup_lambda_mocks(mock_clients["lambda_client"])
        _setup_iam_mocks(mock_clients["iam"])

        mock_clients["sfn"].exceptions.StateMachineAlreadyExists = _FakeStateMachineAlreadyExists
        mock_clients["sfn"].create_state_machine.side_effect = _FakeStateMachineAlreadyExists(
            "State machine already exists"
        )

        result = provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        assert mock_clients["sfn"].update_state_machine.call_count == 1
        assert f"ml-test-pipeline-{SHORT_ID}-sfn" in result["stateMachineArn"]


class TestDeletePipelineResources:
    """Test the delete_pipeline_resources flow.

    (cleanup)
    """

    def test_deletes_all_resources(self, provisioner, mock_clients):
        """All per-pipeline resources are deleted from the satellite region."""
        # Setup mocks for successful deletion
        mock_clients["events"].list_targets_by_rule.return_value = {
            "Targets": [{"Id": f"pipeline-{SHORT_ID}-exec-status"}]
        }
        mock_clients["events"].remove_targets.return_value = {}
        mock_clients["events"].delete_rule.return_value = {}
        mock_clients["lambda_client"].delete_function.return_value = {}
        mock_clients["sfn"].delete_state_machine.return_value = {}
        mock_clients["lambda_client"].get_paginator.return_value.paginate.return_value = [
            {
                "Functions": [
                    {"FunctionName": f"ml-test-pipeline-{SHORT_ID}-node-extract"},
                    {"FunctionName": f"ml-test-pipeline-{SHORT_ID}-node-ainode"},
                    {"FunctionName": "ml-test-pipeline-other-node-x"},  # unrelated
                ]
            }
        ]
        mock_clients["sqs"].get_queue_url.side_effect = lambda **kw: {
            "QueueUrl": f"https://sqs.{SATELLITE_REGION}.amazonaws.com/{SATELLITE_ACCOUNT}/{kw['QueueName']}"
        }
        mock_clients["sqs"].delete_queue.return_value = {}
        mock_clients["iam"].list_role_policies.return_value = {
            "PolicyNames": [f"ml-test-pipeline-{SHORT_ID}-policy"]
        }
        mock_clients["iam"].list_attached_role_policies.return_value = {"AttachedPolicies": []}
        mock_clients["iam"].delete_role_policy.return_value = {}
        mock_clients["iam"].delete_role.return_value = {}

        result = provisioner.delete_pipeline_resources(pipeline_id=PIPELINE_ID)

        # EventBridge rule deleted
        mock_clients["events"].delete_rule.assert_called_once_with(
            Name=f"ml-test-pipeline-{SHORT_ID}-exec-status"
        )

        # Trigger Lambda deleted
        # delete_function called for: trigger + 2 node lambdas = 3
        assert mock_clients["lambda_client"].delete_function.call_count == 3

        # SFN state machine deleted
        mock_clients["sfn"].delete_state_machine.assert_called_once()

        # SQS queues deleted (trigger + dlq)
        assert mock_clients["sqs"].delete_queue.call_count == 2

        # IAM role deleted
        mock_clients["iam"].delete_role.assert_called_once_with(
            RoleName=f"ml-test-pipeline-{SHORT_ID}-role"
        )

        assert result["pipeline_id"] == PIPELINE_ID
        assert len(result["deleted"]) > 0

    def test_idempotent_when_resources_already_deleted(self, provisioner, mock_clients):
        """Deletion succeeds even if resources are already gone."""
        # EventBridge: rule not found
        mock_clients["events"].list_targets_by_rule.side_effect = Exception(
            "ResourceNotFoundException"
        )

        # Lambda: function not found
        mock_clients["lambda_client"].delete_function.side_effect = Exception(
            "ResourceNotFoundException"
        )

        # SFN: state machine not found
        mock_clients["sfn"].delete_state_machine.side_effect = Exception("StateMachineDoesNotExist")

        # Node lambdas: list returns empty
        mock_clients["lambda_client"].get_paginator.return_value.paginate.return_value = [
            {"Functions": []}
        ]

        # SQS: queues not found
        mock_clients["sqs"].get_queue_url.side_effect = Exception("QueueDoesNotExist")

        # IAM: role not found
        mock_clients["iam"].list_role_policies.side_effect = Exception("NoSuchEntity")

        # Should not raise
        result = provisioner.delete_pipeline_resources(pipeline_id=PIPELINE_ID)
        assert result["pipeline_id"] == PIPELINE_ID

    def test_only_deletes_matching_node_lambdas(self, provisioner, mock_clients):
        """Only node Lambdas matching the pipeline prefix are deleted."""
        mock_clients["events"].list_targets_by_rule.return_value = {"Targets": []}
        mock_clients["events"].delete_rule.return_value = {}
        mock_clients["lambda_client"].delete_function.return_value = {}
        mock_clients["sfn"].delete_state_machine.return_value = {}
        mock_clients["lambda_client"].get_paginator.return_value.paginate.return_value = [
            {
                "Functions": [
                    {"FunctionName": f"ml-test-pipeline-{SHORT_ID}-node-extract"},
                    {"FunctionName": "ml-test-pipeline-ffffffff-node-other"},  # different pipeline
                ]
            }
        ]
        mock_clients["sqs"].get_queue_url.side_effect = lambda **kw: {
            "QueueUrl": f"https://sqs.{SATELLITE_REGION}.amazonaws.com/{SATELLITE_ACCOUNT}/{kw['QueueName']}"
        }
        mock_clients["sqs"].delete_queue.return_value = {}
        mock_clients["iam"].list_role_policies.return_value = {"PolicyNames": []}
        mock_clients["iam"].list_attached_role_policies.return_value = {"AttachedPolicies": []}
        mock_clients["iam"].delete_role.return_value = {}

        provisioner.delete_pipeline_resources(pipeline_id=PIPELINE_ID)

        # delete_function: trigger + 1 matching node lambda = 2
        # (the ffffffff one should NOT be deleted)
        delete_calls = mock_clients["lambda_client"].delete_function.call_args_list
        deleted_names = [c.kwargs.get("FunctionName", "") for c in delete_calls]
        assert f"ml-test-pipeline-{SHORT_ID}-trigger" in deleted_names
        assert f"ml-test-pipeline-{SHORT_ID}-node-extract" in deleted_names
        assert "ml-test-pipeline-ffffffff-node-other" not in deleted_names


class TestIAMRoleConfiguration:
    """Test IAM role configuration details."""

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_role_trusts_lambda_and_sfn(self, mock_sleep, provisioner, mock_clients):
        """Pipeline role trusts both Lambda and Step Functions services."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        create_role_call = mock_clients["iam"].create_role.call_args
        trust_policy = json.loads(create_role_call.kwargs["AssumeRolePolicyDocument"])
        principals = trust_policy["Statement"][0]["Principal"]["Service"]

        assert "lambda.amazonaws.com" in principals
        assert "states.amazonaws.com" in principals

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_role_has_pipeline_io_bucket_access(self, mock_sleep, provisioner, mock_clients):
        """Pipeline role has S3 access to the pipeline I/O bucket."""
        _setup_all_mocks(mock_clients)

        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
        )

        put_policy_call = mock_clients["iam"].put_role_policy.call_args
        policy = json.loads(put_policy_call.kwargs["PolicyDocument"])

        s3_statement = next(s for s in policy["Statement"] if s["Sid"] == "PipelineIOBucketAccess")
        assert f"arn:aws:s3:::{IO_BUCKET}" in s3_statement["Resource"]
        assert f"arn:aws:s3:::{IO_BUCKET}/*" in s3_statement["Resource"]


class TestParseS3Uri:
    """Test the S3 URI parser."""

    def test_valid_uri(self):
        bucket, key = SatellitePipelineProvisioner._parse_s3_uri("s3://my-bucket/path/to/file.zip")
        assert bucket == "my-bucket"
        assert key == "path/to/file.zip"

    def test_invalid_uri_raises(self):
        with pytest.raises(ValueError, match="Invalid S3 URI"):
            SatellitePipelineProvisioner._parse_s3_uri("https://example.com/file.zip")


class TestSatelliteRoleS3Scope:
    """The satellite pipeline role's only S3 grant names its own I/O bucket."""

    @patch("pipelines.infra.satellite_pipeline_provisioner.time.sleep")
    def test_the_only_s3_statement_names_the_io_bucket(self, mock_sleep, provisioner, mock_clients):
        _setup_all_mocks(mock_clients)
        provisioner.provision_pipeline_resources(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            configuration=_make_configuration(),
            event_bus_name=EVENT_BUS,
            pipeline_io_bucket=IO_BUCKET,
            node_packages=NODE_PACKAGES,
            lambda_layers=LAMBDA_LAYERS,
        )
        documents = [
            json.loads(call.kwargs["PolicyDocument"])
            for call in mock_clients["iam"].put_role_policy.call_args_list
        ]
        s3_statements = [
            s
            for d in documents
            for s in d["Statement"]
            if any(str(a).startswith("s3:") or a == "*" for a in s["Action"])
        ]
        assert s3_statements
        for statement in s3_statements:
            assert "NotResource" not in statement
            resources = statement["Resource"]
            resources = [resources] if isinstance(resources, str) else resources
            assert set(resources) <= {
                f"arn:aws:s3:::{IO_BUCKET}",
                f"arn:aws:s3:::{IO_BUCKET}/*",
            }, resources

    @pytest.mark.parametrize("bucket", ["", "*", "ml-dev-*", "a/b"])
    def test_a_missing_or_patterned_bucket_is_refused(self, provisioner, bucket):
        with pytest.raises(ValueError, match="I/O bucket"):
            provisioner._create_pipeline_role(
                pipeline_id=PIPELINE_ID,
                short_id=SHORT_ID,
                tenant_id=TENANT_ID,
                pipeline_io_bucket=bucket,
                queue_arn="arn:aws:sqs:eu-west-1:222222222222:q",
                dlq_arn="arn:aws:sqs:eu-west-1:222222222222:dlq",
                event_bus_name=EVENT_BUS,
            )
