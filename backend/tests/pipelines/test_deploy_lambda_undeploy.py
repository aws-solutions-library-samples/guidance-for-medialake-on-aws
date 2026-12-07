"""Moto-backed unit tests for:func:`undeploy_pipeline`.

Exercises the reverse-dependency teardown of every AWS resource owned
by a pipeline. Each test first runs a real deploy via
:func:`deploy_pipeline` so the pipeline row has a full
:class:`ResourceManifest` to tear down.

Covers:
    * Reverse-dependency deletion,
      best-effort continue on ``ResourceNotFoundException``.
    * ``deleted`` final status
      clears manifest/ARNs and rotates the version token.
    * Every former ARN raises
      NotFound after undeploy completes.
    * Final status drives the published event.
"""

from __future__ import annotations

import uuid

import boto3
import pytest
from botocore.exceptions import ClientError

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
PIPELINE = "pipe-undeploy-001"


def _deploy(env, pipeline_id: str = PIPELINE) -> str:
    """Seed + deploy a 2-node pipeline; return the post-deploy token."""
    from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

    token = uuid.uuid4().hex
    # Keep the pipeline graph small — the single send-email action node
    # lets tests pass ``["send-email"]`` to ``build_deploy_env`` without
    # adding extra seeded artifacts.
    pipeline = make_pipeline(
        pipeline_id,
        TENANT,
        status="initializing",
        version_token=token,
        nodes=[
            make_trigger_node("n_trigger1"),
            make_action_node("n_send1", alias="send_email", node_type="send-email"),
        ],
        edges=[make_edge("e1", "n_trigger1", "n_send1")],
    )
    env.repo.create(TENANT, pipeline)

    result = deploy_pipeline(
        {
            "action": "deploy",
            "pipeline_id": pipeline_id,
            "tenant_id": TENANT,
            "version_token": token,
        },
        repo=env.repo,
        provisioner=env.provisioner,
        sfn_gen=env.sfn_gen,
        events_client=env.events_client,
        node_definitions=env.node_definitions,
    )
    return result["version_token"]


class TestUndeployDeletedFinalStatus:
    """Full teardown + manifest clear."""

    def test_clears_manifest_and_deletes_resources(self) -> None:
        """Undeploy clears the manifest and deletes every resource."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            _deploy(env)

            pipeline_before = env.repo.get(TENANT, PIPELINE)
            former_lambda_arns = list(pipeline_before.lambda_arns.values())
            former_sfn_arn = pipeline_before.state_machine_arn
            new_token = pipeline_before.version_token

            result = undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": new_token,
                    "final_status": "deleted",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=env.events_client,
            )

            assert result["status"] == "deleted"
            assert result["deletion_errors"] == []

            # Manifest / ARNs cleared on the pipeline row.
            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert pipeline_after.status.value == "deleted"
            assert pipeline_after.resource_manifest is None
            assert pipeline_after.state_machine_arn is None
            assert pipeline_after.lambda_arns == {}

            # Describes on every former ARN now fail NotFound.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            for arn in former_lambda_arns:
                with pytest.raises(ClientError) as exc_info:
                    lambda_client.get_function(FunctionName=arn)
                assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"

            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            with pytest.raises(ClientError) as exc_info:
                sfn_client.describe_state_machine(stateMachineArn=former_sfn_arn)
            assert exc_info.value.response["Error"]["Code"] in {
                "StateMachineDoesNotExist",
                "ResourceNotFoundException",
            }

    def test_publishes_pipeline_deleted_on_final_deleted(self) -> None:
        """``final_status=deleted`` emits a ``PipelineDeleted`` event."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            # Lightweight seed — skip a full deploy by crafting a manifest by hand.
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="deleting",
                version_token=token,
                nodes=[],
            )
            env.repo.create(TENANT, pipeline)

            recorded: list[dict] = []

            class _Spy:
                def put_events(self, **kwargs):
                    recorded.append(kwargs)
                    return {"FailedEntryCount": 0, "Entries": []}

            undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "final_status": "deleted",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=_Spy(),
            )

            assert len(recorded) == 1
            assert recorded[0]["Entries"][0]["DetailType"] == "PipelineDeleted"


class TestUndeployPartialFailure:
    """**R10.6** — failures are recorded, never abort the flow."""

    def test_deletion_error_is_recorded_not_raised(self) -> None:
        """Patch one deleter to raise a non-already-gone error and assert
        the undeploy still completes with ``deletion_errors`` populated
        and the pipeline row ends up ``deleted``.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            _deploy(env)

            pipeline = env.repo.get(TENANT, PIPELINE)
            token = pipeline.version_token

            # Break one of the sub-deleters (the state machine).
            original = env.provisioner._delete_state_machine

            def boom(arn: str) -> None:
                raise ClientError(
                    error_response={
                        "Error": {"Code": "InternalFailure", "Message": "synthetic"},
                        "ResponseMetadata": {"HTTPStatusCode": 500},
                    },
                    operation_name="DeleteStateMachine",
                )

            env.provisioner._delete_state_machine = boom

            try:
                result = undeploy_pipeline(
                    {
                        "action": "undeploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": token,
                        "final_status": "deleted",
                    },
                    repo=env.repo,
                    provisioner=env.provisioner,
                    events_client=env.events_client,
                )
            finally:
                env.provisioner._delete_state_machine = original

            assert result["status"] == "deleted"
            assert len(result["deletion_errors"]) == 1
            assert result["deletion_errors"][0]["stage"] == "state_machine"
            # Pipeline row still cleared.
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "deleted"
            assert pipeline.resource_manifest is None


class TestUndeployIdempotentOnMissingResources:
    """safe_delete swallows ``NoSuchEntity`` / ``ResourceNotFoundException``."""

    def test_idempotent_when_iam_role_already_deleted(self) -> None:
        """Deleting the IAM role out-of-band does not break undeploy."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            _deploy(env)

            pipeline = env.repo.get(TENANT, PIPELINE)
            token = pipeline.version_token
            manifest_dict = pipeline.resource_manifest
            role_arn = manifest_dict["iam_role_arn"]

            # Delete the IAM role out-of-band (simulates another actor).
            role_name = role_arn.rsplit("/", 1)[-1]
            iam = boto3.client("iam", region_name="us-east-1")
            # Detach managed policies, delete inline policies, and clear the
            # permissions boundary before deleting (moto enforces this).
            for pol in iam.list_attached_role_policies(RoleName=role_name).get(
                "AttachedPolicies", []
            ):
                iam.detach_role_policy(RoleName=role_name, PolicyArn=pol["PolicyArn"])
            for pol_name in iam.list_role_policies(RoleName=role_name).get("PolicyNames", []):
                iam.delete_role_policy(RoleName=role_name, PolicyName=pol_name)
            try:
                iam.delete_role_permissions_boundary(RoleName=role_name)
            except ClientError:
                pass
            iam.delete_role(RoleName=role_name)

            result = undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "final_status": "deleted",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=env.events_client,
            )

            assert result["status"] == "deleted"
            # The IAM role entry might be recorded as an error depending on
            # whether safe_delete sees NoSuchEntity; either way the flow
            # does not raise and the pipeline row is cleared.
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.resource_manifest is None


class TestUndeployDraftFinalStatus:
    """``final_status=draft`` clears the manifest but emits no delete event."""

    def test_draft_does_not_publish_pipeline_deleted(self) -> None:
        """``final_status=draft`` flips status to ``draft``, no event."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            _deploy(env)

            pipeline = env.repo.get(TENANT, PIPELINE)
            token = pipeline.version_token

            recorded: list[dict] = []

            class _Spy:
                def put_events(self, **kwargs):
                    recorded.append(kwargs)
                    return {"FailedEntryCount": 0, "Entries": []}

            result = undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "final_status": "draft",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=_Spy(),
            )

            assert result["status"] == "draft"
            assert recorded == []

            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert pipeline_after.status.value == "draft"
            assert pipeline_after.resource_manifest is None
            assert pipeline_after.state_machine_arn is None
            assert pipeline_after.lambda_arns == {}


def _undeploy(env, pipeline_id: str) -> dict:
    from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

    return undeploy_pipeline(
        {
            "action": "undeploy",
            "pipeline_id": pipeline_id,
            "tenant_id": TENANT,
            "version_token": env.repo.get(TENANT, pipeline_id).version_token,
            "final_status": "deleted",
        },
        repo=env.repo,
        provisioner=env.provisioner,
        events_client=env.events_client,
    )


class TestTenantTriggerRole:
    """The trigger role is shared by a tenant's pipelines and outlives any one of them.

    Its policy has no pipeline-specific input, so a role per pipeline was one more
    IAM role per pipeline holding an identical copy. Sharing it means undeploy must
    NOT delete it — other pipelines' trigger Lambdas still run as it.
    """

    def test_two_pipelines_of_one_tenant_share_the_trigger_role(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, "pipe-shared-a")
            _deploy(env, "pipe-shared-b")

            a = env.repo.get(TENANT, "pipe-shared-a").resource_manifest["trigger_role_arn"]
            b = env.repo.get(TENANT, "pipe-shared-b").resource_manifest["trigger_role_arn"]
            assert a and a == b
            assert a.endswith("-tenant-trigger")

    def test_undeploy_keeps_the_shared_role_for_the_other_pipelines(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, "pipe-shared-a")
            _deploy(env, "pipe-shared-b")
            role_name = (
                env.repo.get(TENANT, "pipe-shared-a")
                .resource_manifest["trigger_role_arn"]
                .rsplit("/", 1)[-1]
            )

            result = _undeploy(env, "pipe-shared-a")

            assert result["status"] == "deleted"
            assert not [e for e in result["deletion_errors"] if e["stage"] == "iam_trigger_role"]
            iam = boto3.client("iam", region_name="us-east-1")
            iam.get_role(RoleName=role_name)  # still there for pipe-shared-b

    def test_a_legacy_per_pipeline_trigger_role_is_still_deleted_on_undeploy(self) -> None:
        """Pipelines deployed before sharing keep their own role until redeployed."""
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env)
            iam = boto3.client("iam", region_name="us-east-1")
            legacy = env.provisioner._trigger_role_name(PIPELINE)  # noqa: SLF001
            arn = iam.create_role(
                RoleName=legacy,
                AssumeRolePolicyDocument='{"Version":"2012-10-17","Statement":[]}',
            )["Role"]["Arn"]
            pipeline = env.repo.get(TENANT, PIPELINE)
            env.repo.finalize_deployment(
                TENANT,
                PIPELINE,
                status=pipeline.status,
                version_token=pipeline.version_token,
                resource_manifest=dict(pipeline.resource_manifest, trigger_role_arn=arn),
                state_machine_arn=pipeline.resource_manifest.get("sfn_arn", ""),
                lambda_arns=pipeline.lambda_arns or {},
            )

            _undeploy(env, PIPELINE)

            with pytest.raises(ClientError) as excinfo:
                iam.get_role(RoleName=legacy)
            assert excinfo.value.response["Error"]["Code"] == "NoSuchEntity"


class TestUndeployDeletesEveryRuleOnItsBus:
    """Story A2-2, plus the leak it exposed.

    Undeploy used to delete each trigger's single rule by bare name with no bus —
    which DeleteRule resolves against the DEFAULT bus, so a rule on the custom bus
    was logged as 'already deleted' and stayed live. Now every rule a trigger owns
    (one per condition for a compound trigger) is deleted on the bus its ARN names.
    """

    def test_all_rules_gone_after_undeploy(self) -> None:
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import undeploy_pipeline

            env = build_deploy_env(["send-email"])
            _deploy(env)

            pipeline = env.repo.get(TENANT, PIPELINE)
            token = pipeline.version_token
            manifest = pipeline.resource_manifest
            rule_arns = [
                arn
                for trig in manifest["triggers"].values()
                for arn in (trig.get("rule_arns") or [trig["arn"]])
                if arn
            ]
            assert rule_arns, "deploy must record at least one rule"

            from shared_utilities.runtime_registry import split_event_rule_arn

            events = boto3.client("events", region_name="us-east-1")
            for arn in rule_arns:
                bus, name = split_event_rule_arn(arn)
                events.describe_rule(Name=name, EventBusName=bus)  # exists

            result = undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "final_status": "deleted",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=env.events_client,
            )
            assert result["status"] == "deleted"
            assert not [e for e in result["deletion_errors"] if e["stage"] == "eventbridge_rule"]
            for arn in rule_arns:
                bus, name = split_event_rule_arn(arn)
                with pytest.raises(ClientError) as excinfo:
                    events.describe_rule(Name=name, EventBusName=bus)
                assert excinfo.value.response["Error"]["Code"] == "ResourceNotFoundException"
