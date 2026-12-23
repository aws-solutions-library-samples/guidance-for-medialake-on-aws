"""Moto-backed unit tests for :func:`test_pipeline` (tasks 9.4 / 9.8).

Exercises the ephemeral-SFN test flow. Covers the invariant
that the deployed pipeline's ``resource_manifest``,
``state_machine_arn``, and ``lambda_arns`` are never mutated by a test
execution.

Covers:
    * Ephemeral resources tagged
      ``mlake:test=true`` + ``mlake:ttl``.
    * Test execution recorded with ``is_test=True``
      and 24-hour ``ttl``.
    * Deployed resources never
      mutated.
    * ``start_from`` extracts the forward subset
      and feeds it to the ephemeral SFN.
"""

from __future__ import annotations

import json
import time
import uuid

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TENANT = "tenant-a"
PIPELINE = "pipe-test-001"


def _seed_deployed_pipeline(env) -> tuple[str, dict]:
    """Seed + deploy a 2-action pipeline and return its ``(token, manifest)``."""
    from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

    token = uuid.uuid4().hex
    pipeline = make_pipeline(
        PIPELINE,
        TENANT,
        status="initializing",
        version_token=token,
        nodes=[
            make_trigger_node("n_trigger1"),
            make_action_node("n_send1", alias="send_email", node_type="send-email"),
            make_action_node("n_gen1", alias="image_gen", node_type="image-generation"),
        ],
        edges=[
            make_edge("e1", "n_trigger1", "n_send1"),
            make_edge("e2", "n_send1", "n_gen1"),
        ],
    )
    env.repo.create(TENANT, pipeline)

    deploy_pipeline(
        {
            "action": "deploy",
            "pipeline_id": PIPELINE,
            "tenant_id": TENANT,
            "version_token": token,
        },
        repo=env.repo,
        provisioner=env.provisioner,
        sfn_gen=env.sfn_gen,
        events_client=env.events_client,
        node_definitions=env.node_definitions,
    )
    pipeline = env.repo.get(TENANT, PIPELINE)
    return pipeline.version_token, dict(pipeline.resource_manifest)


class TestReusesDeployedResources:
    """Deployed pipelines reuse Lambdas + IAM role; only a new SFN is created."""

    def test_test_action_does_not_mutate_deployed_manifest(self) -> None:
        """

        After a test execution, the deployed pipeline row's
        ``resource_manifest``, ``state_machine_arn``, and
        ``lambda_arns`` are byte-identical to the pre-test snapshot.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            _token, manifest_before = _seed_deployed_pipeline(env)

            pipeline_before = env.repo.get(TENANT, PIPELINE)
            sfn_arn_before = pipeline_before.state_machine_arn
            lambda_arns_before = dict(pipeline_before.lambda_arns)

            # Take a Lambda-count snapshot from moto before the test runs.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            lambdas_before = sorted(
                fn["FunctionArn"] for fn in lambda_client.list_functions()["Functions"]
            )

            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {"hello": "world"},
                    "timeout_seconds": 300,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            assert result["status"] == "started"
            assert result["reused_deployed_resources"] is True
            assert result["ephemeral_sfn_arn"] != sfn_arn_before

            # Deployed row is untouched.
            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert dict(pipeline_after.resource_manifest) == manifest_before
            assert pipeline_after.state_machine_arn == sfn_arn_before
            assert dict(pipeline_after.lambda_arns) == lambda_arns_before

            # No new Lambdas were created.
            lambdas_after = sorted(
                fn["FunctionArn"] for fn in lambda_client.list_functions()["Functions"]
            )
            assert lambdas_after == lambdas_before


class TestEphemeralResourceTags:
    """Ephemeral SFN carries ``mlake:test=true`` and a matching ``mlake:ttl``."""

    def test_ephemeral_sfn_is_tagged_for_cleanup(self) -> None:
        """

        ``mlake:test=true`` and ``mlake:ttl ≈ now + timeout + 60``.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            _seed_deployed_pipeline(env)

            timeout_seconds = 300
            call_time = int(time.time())
            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "timeout_seconds": timeout_seconds,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            tags_resp = sfn_client.list_tags_for_resource(resourceArn=result["ephemeral_sfn_arn"])
            tags = {t["key"]: t["value"] for t in tags_resp["tags"]}

            assert tags.get("mlake:test") == "true"
            assert "mlake:ttl" in tags
            ttl_val = int(tags["mlake:ttl"])
            # Accept some slack between call_time and the handler's clock.
            assert ttl_val >= call_time + timeout_seconds + 60 - 5
            assert ttl_val <= call_time + timeout_seconds + 60 + 30


class TestExtractSubset:
    """``start_from`` produces an ephemeral SFN whose ASL begins with that node."""

    def test_start_from_extracts_subset(self) -> None:
        """

        The ephemeral SFN definition starts at the node identified by
        ``start_from`` (or rather at its alias, which is the SFN state
        name). Nodes upstream of ``start_from`` are absent.
        """
        with mock_aws():
            import json as _json

            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            _seed_deployed_pipeline(env)

            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "start_from": "n_gen1",  # skip send-email
                    "timeout_seconds": 300,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            sm = sfn_client.describe_state_machine(stateMachineArn=result["ephemeral_sfn_arn"])
            asl = _json.loads(sm["definition"])

            # StartAt matches the alias of the start_from node.
            assert asl["StartAt"] == "image_gen"
            # The subset contains only image_gen + its error handler.
            state_names = set(asl["States"].keys())
            assert "image_gen" in state_names
            assert "send_email" not in state_names


class TestDraftPipelineEphemeralProvisioning:
    """Draft pipelines deploy ephemeral Lambdas + IAM + SFN without persisting."""

    def test_draft_creates_ephemeral_resources_and_does_not_update_manifest(self) -> None:
        """Pipeline stays ``draft`` with no manifest after a test run."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=token,
                nodes=[
                    make_trigger_node("n_trigger1"),
                    make_action_node("n_send1", alias="send_email", node_type="send-email"),
                ],
                edges=[make_edge("e1", "n_trigger1", "n_send1")],
            )
            env.repo.create(TENANT, pipeline)

            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "timeout_seconds": 300,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            assert result["status"] == "started"
            assert result["reused_deployed_resources"] is False

            # Draft row still carries no manifest.
            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert pipeline_after.status.value == "draft"
            assert pipeline_after.resource_manifest is None
            assert pipeline_after.state_machine_arn is None
            assert pipeline_after.lambda_arns == {}


class TestExecutionRecorded:
    """**R6.9** — test execution row has ``is_test=True`` and 24-hour TTL."""

    def test_execution_row_persisted_with_is_test_and_ttl(self) -> None:
        """The executions table carries the ephemeral execution with the
        mandatory ``is_test=True`` + ``ttl`` fields.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=token,
                nodes=[
                    make_trigger_node("n_trigger1"),
                    make_action_node("n_send1", alias="send_email", node_type="send-email"),
                ],
                edges=[make_edge("e1", "n_trigger1", "n_send1")],
            )
            env.repo.create(TENANT, pipeline)

            call_time = int(time.time())
            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "timeout_seconds": 300,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            execution = env.execution_repo.get_execution(TENANT, result["test_execution_id"])
            assert execution is not None
            assert execution.is_test is True
            assert execution.ttl is not None
            assert execution.ttl >= call_time + 86400 - 5
            assert execution.ttl <= call_time + 86400 + 30
            assert execution.trigger_source == "test"
            assert execution.execution_id.startswith("test_")


class TestStartInputCarriesRunIdentity:
    """The test run's start input carries ``pipeline_name`` and ``triggered_by``.

    Every node's Parameters read both, and a JSONPath to a missing key fails the
    state with ``States.Runtime``. A test run is always started by the calling user.
    """

    def test_test_run_names_the_pipeline_and_the_calling_user(self) -> None:
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email"])
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=uuid.uuid4().hex,
                nodes=[
                    make_trigger_node("n_trigger1"),
                    make_action_node("n_send1", alias="send_email", node_type="send-email"),
                ],
                edges=[make_edge("e1", "n_trigger1", "n_send1")],
            )
            env.repo.create(TENANT, pipeline)

            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "timeout_seconds": 300,
                    "user_id": "user-fay",
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            execution = env.execution_repo.get_execution(TENANT, result["test_execution_id"])
            described = sfn_client.describe_execution(executionArn=execution.execution_arn)
            context = json.loads(described["input"])["context"]
            assert context["pipeline_name"] == f"test-pipeline-{PIPELINE}"
            assert context["triggered_by"] == "user-fay"
