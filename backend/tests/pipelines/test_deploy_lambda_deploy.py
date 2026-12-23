"""Moto-backed unit tests for :func:`deploy_pipeline` (task 9.2 / 9.7).

Exercises the full four-tier provisioning flow end-to-end against
moto-backed DynamoDB, Lambda, Step Functions, IAM, EventBridge, SQS,
and S3. Every test seeds a real pipeline row, invokes
:func:`deploy_pipeline` with explicit dependencies, then inspects the
resulting AWS state through the same boto3 clients the handler used.

Covers:
    * Four-tier provisioning writes a full
      manifest and flips status to ``DEPLOYED``.
    * Stale ``version_token`` exits
      silently without touching AWS.
    * Tier 2 failure rolls every tracked
      resource back and populates ``deployment_error``.
    * Status transitions observable per
      sub-stage.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import patch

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
    EVENT_BUS_NAME,
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


TENANT = "tenant-a"
PIPELINE = "pipe-deploy-001"


def _seed_initializing_pipeline(
    repo,
    *,
    status: str = "initializing",
    version_token: str | None = None,
) -> str:
    """Seed a 2-action + 1-trigger pipeline row and return the token used."""
    token = version_token or uuid.uuid4().hex
    nodes = [
        make_trigger_node("n_trigger1"),
        make_action_node("n_send1", alias="send_email", node_type="send-email"),
        make_action_node("n_gen1", alias="image_gen", node_type="image-generation"),
    ]
    edges = [
        make_edge("e1", "n_trigger1", "n_send1"),
        make_edge("e2", "n_send1", "n_gen1"),
    ]
    pipeline = make_pipeline(
        PIPELINE,
        TENANT,
        status=status,
        version_token=token,
        nodes=nodes,
        edges=edges,
    )
    repo.create(TENANT, pipeline)
    return token


class TestHappyPathFirstDeploy:
    """Full happy-path deploy produces a manifest and flips status."""

    def test_deploy_pipeline_transitions_to_deployed(self) -> None:
        """End-to-end deploy walks all four tiers and lands on ``DEPLOYED``."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            result = deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "user_id": "user-1",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

            assert result["status"] == "deployed"
            assert result["pipeline_id"] == PIPELINE

            # Pipeline row is DEPLOYED with non-empty manifest.
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "deployed"
            assert pipeline.resource_manifest is not None
            assert pipeline.state_machine_arn
            assert len(pipeline.lambda_arns) == 2
            assert "send_email" in pipeline.lambda_arns
            assert "image_gen" in pipeline.lambda_arns

            # Lambda functions exist in moto's Lambda backend.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            for arn in pipeline.lambda_arns.values():
                fn = lambda_client.get_function(FunctionName=arn)
                assert fn["Configuration"]["FunctionArn"] == arn

            # SFN state machine exists.
            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            sm = sfn_client.describe_state_machine(stateMachineArn=pipeline.state_machine_arn)
            assert sm["stateMachineArn"] == pipeline.state_machine_arn

    def test_deploy_publishes_pipeline_deployed_event(self) -> None:
        """Deploy emits a ``PipelineDeployed`` event to the configured bus."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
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

            # Install a spy on the events client passed through.
            recorded: list[dict] = []

            class _Spy:
                def put_events(self, **kwargs):
                    recorded.append(kwargs)
                    return {"FailedEntryCount": 0, "Entries": []}

            from pipelines.workers.deploy_pipeline.handler import requester_label

            # The API sends the requester's display name; the worker has no request context.
            with requester_label({"user_id": "user-123", "user_label": "Ann Smith"}):
                deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": token,
                        "user_id": "user-123",
                    },
                    repo=env.repo,
                    provisioner=env.provisioner,
                    sfn_gen=env.sfn_gen,
                    events_client=_Spy(),
                    node_definitions=env.node_definitions,
                )

            assert len(recorded) == 1
            entry = recorded[0]["Entries"][0]
            assert entry["EventBusName"] == EVENT_BUS_NAME
            assert entry["DetailType"] == "PipelineDeployed"
            assert entry["Source"] == "media-lake.pipelines"
            # The worker publishes a dict, so the class's activity declaration only
            # reaches the event if the worker applies it (found live: the deploy row
            # in the Activity page had no actor, action or pipeline name).
            activity = json.loads(entry["Detail"])["activity"]
            assert activity["actor"]["label"] == "Ann Smith"
            assert activity["action"] == "deployed"
            assert activity["resource"]["type"] == "pipeline"
            assert activity["resource"]["id"] == PIPELINE
            assert activity["severity"] == "info"


class TestNoOpRedeploy:
    """A redeploy with nothing changed still converges the log subscription."""

    def test_no_op_redeploy_reapplies_the_log_subscription_filter(self) -> None:
        """The filter pattern lives in code; a release that widens it must reach
        a pipeline whose definition did not change, or Playback coverage stays
        partial for every run through the newly covered state types."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            # Deploy with the ingest wired, as a deployed environment has it.
            env.provisioner._sfn_events_ingest_arn = "arn:aws:lambda:us-east-1:1:function:ingest"
            # Action nodes only: the fixture trigger's rule reads as a change on
            # every redeploy, and this test needs a redeploy with no changes.
            token = uuid.uuid4().hex
            env.repo.create(
                TENANT,
                make_pipeline(
                    PIPELINE,
                    TENANT,
                    status="initializing",
                    version_token=token,
                    nodes=[
                        make_action_node("n_send1", alias="send_email", node_type="send-email"),
                        make_action_node("n_gen1", alias="image_gen", node_type="image-generation"),
                    ],
                    edges=[make_edge("e1", "n_send1", "n_gen1")],
                ),
            )
            deploy_kwargs = {
                "repo": env.repo,
                "provisioner": env.provisioner,
                "sfn_gen": env.sfn_gen,
                "events_client": env.events_client,
                "node_definitions": env.node_definitions,
            }
            first = deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                },
                **deploy_kwargs,
            )
            assert first["status"] == "deployed"
            deployed = env.repo.get(TENANT, PIPELINE)
            log_group = deployed.resource_manifest.get("sfn_log_group")
            assert log_group, "the manifest records the vended log group"

            # Redeploy exactly as the API does: same config, fresh lock token.
            new_token = uuid.uuid4().hex
            env.repo.conditional_update_status(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                expected_token=deployed.version_token,
                expected_status="deployed",
                new_status="initializing",
                new_version_token=new_token,
            )
            with patch.object(
                env.provisioner, "ensure_sfn_log_subscription", return_value=True
            ) as subscribe:
                second = deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": new_token,
                    },
                    **deploy_kwargs,
                )

            assert second["status"] == "deployed"
            assert second.get("no_op") is True
            subscribe.assert_called_once_with(log_group)

    def test_no_op_redeploy_survives_a_subscription_failure(self) -> None:
        """The subscription upsert sits outside the provisioning try/rollback with
        the lock already taken; an escaping exception would strand the row in
        ``provisioning``. It must stay best-effort and the no-op must still land."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email"])
            env.provisioner._sfn_events_ingest_arn = "arn:aws:lambda:us-east-1:1:function:ingest"
            token = uuid.uuid4().hex
            env.repo.create(
                TENANT,
                make_pipeline(
                    PIPELINE,
                    TENANT,
                    status="initializing",
                    version_token=token,
                    nodes=[make_action_node("n_send1", alias="send_email", node_type="send-email")],
                    edges=[],
                ),
            )
            deploy_kwargs = {
                "repo": env.repo,
                "provisioner": env.provisioner,
                "sfn_gen": env.sfn_gen,
                "events_client": env.events_client,
                "node_definitions": env.node_definitions,
            }
            deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                },
                **deploy_kwargs,
            )
            deployed = env.repo.get(TENANT, PIPELINE)
            new_token = uuid.uuid4().hex
            env.repo.conditional_update_status(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                expected_token=deployed.version_token,
                expected_status="deployed",
                new_status="initializing",
                new_version_token=new_token,
            )
            with patch.object(
                env.provisioner,
                "ensure_sfn_log_subscription",
                side_effect=RuntimeError("logs client exploded"),
            ):
                second = deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": new_token,
                    },
                    **deploy_kwargs,
                )

            assert second["status"] == "deployed"
            assert second.get("no_op") is True
            assert env.repo.get(TENANT, PIPELINE).status.value == "deployed"


class TestResourceManifestHashes:
    """Successful deploys populate the manifest with all required hashes."""

    def test_manifest_hashes_are_populated(self) -> None:
        """``code_sha256``, ``config_hash``, and ``graph_hash`` are non-empty."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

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
            manifest = pipeline.resource_manifest
            assert manifest is not None
            assert manifest["graph_hash"]
            assert all(c in "0123456789abcdef" for c in manifest["graph_hash"])
            assert manifest["sfn_definition_hash"]
            for entry in manifest["lambdas"].values():
                assert entry["code_sha256"]
                assert entry["config_hash"]
                assert entry["version"] == "1.0.0"

    def test_manifest_records_as_ran_version_and_alias(self) -> None:
        """Deploy publishes an SFN version and moves the env alias.

        The manifest must carry both the published version ARN and the alias
        ARN so replay and StartExecution-against-alias can
        resolve the as-ran identity.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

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

            manifest = env.repo.get(TENANT, PIPELINE).resource_manifest
            assert manifest is not None
            sfn_arn = manifest["sfn_arn"]
            # Version ARN is the base ARN with a numeric version qualifier.
            assert manifest["sfn_version_arn"].startswith(sfn_arn + ":")
            assert manifest["sfn_version_arn"].rsplit(":", 1)[1].isdigit()
            # Alias ARN targets the "test" environment alias.
            assert manifest["sfn_alias_arn"].endswith(":test")

    def test_trigger_lambda_starts_executions_against_alias(self) -> None:
        """The trigger Lambda's STATE_MACHINE_ARN is the alias ARN.

        StartExecution must target the environment alias so new runs bind to
        the current published version (in-flight runs keep their own version).
        We spy on ``create_trigger_resources`` to capture the env the deploy
        wires into the trigger Lambda — the exact surface the trigger change touched.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            captured: dict = {}
            original = env.provisioner.create_trigger_resources

            def _spy(*args, **kwargs):
                captured["trigger_lambda_env"] = kwargs.get("trigger_lambda_env", {})
                return original(*args, **kwargs)

            env.provisioner.create_trigger_resources = _spy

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

            manifest = env.repo.get(TENANT, PIPELINE).resource_manifest
            trigger_env = captured["trigger_lambda_env"]
            # The trigger fires against the alias, not the bare state machine.
            assert trigger_env["STATE_MACHINE_ARN"] == manifest["sfn_alias_arn"]
            assert trigger_env["STATE_MACHINE_ARN"].endswith(":test")
            assert trigger_env["STATE_MACHINE_ARN"] != manifest["sfn_arn"]

    def test_trigger_lambda_runs_as_its_own_role_with_bookkeeping_tables(self) -> None:
        """Story A1-4: the trigger Lambda gets a dedicated role and the table env.

        Until now the trigger ran as the shared NODE role and its env never named
        EXECUTIONS_TABLE / RUN_GROUPS_TABLE, so the execution stamp and run-group
        gate were silent no-ops on every deployed pipeline.
        """
        with (
            mock_aws(),
            patch.dict(
                "os.environ",
                {
                    "EXECUTIONS_TABLE": "mlake-dev-pipeline-executions",
                    "PIPELINES_TABLE": "mlake-dev-pipelines",
                    "TRIGGER_STATE_TABLE": "mlake-dev-pipeline-trigger-state",
                },
            ),
        ):
            import pipelines.workers.deploy_pipeline.handler as h
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            captured: dict = {}
            original = env.provisioner.create_trigger_resources

            def _spy(*args, **kwargs):
                captured["trigger_lambda_env"] = kwargs.get("trigger_lambda_env", {})
                captured["trigger_lambda_role_arn"] = kwargs.get("trigger_lambda_role_arn", "")
                return original(*args, **kwargs)

            env.provisioner.create_trigger_resources = _spy

            with (
                patch.object(h, "EXECUTIONS_TABLE", "mlake-dev-pipeline-executions"),
                patch.object(h, "PIPELINES_TABLE", "mlake-dev-pipelines"),
                patch.object(h, "TRIGGER_STATE_TABLE", "mlake-dev-pipeline-trigger-state"),
            ):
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

            manifest = env.repo.get(TENANT, PIPELINE).resource_manifest
            trigger_env = captured["trigger_lambda_env"]
            assert trigger_env["EXECUTIONS_TABLE"] == "mlake-dev-pipeline-executions"
            # Run-group rows live in the PIPELINES table.
            assert trigger_env["RUN_GROUPS_TABLE"] == "mlake-dev-pipelines"
            assert trigger_env["TRIGGER_STATE_TABLE"] == "mlake-dev-pipeline-trigger-state"

            # The trigger Lambda is passed the trigger role, not the node role.
            trigger_role = captured["trigger_lambda_role_arn"]
            assert trigger_role
            assert trigger_role != manifest["iam_role_arn"]
            assert trigger_role.split("/")[-1].endswith("-trigger")
            # ...and the manifest records it so undeploy can delete it.
            assert manifest["trigger_role_arn"] == trigger_role


class TestStatusTransitions:
    """The pipeline row advances through every documented sub-stage."""

    def test_status_progresses_through_substages(self) -> None:
        """Successive ``repo.update_status`` / ``conditional_update_status``
        calls step through ``provisioning`` and the sub-stages before
        ``deployed``.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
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

            # Spy on both status-writing methods.
            observed: list[str] = []
            original_cond = env.repo.conditional_update_status
            original_update = env.repo.update_status

            def spy_cond(*args, **kwargs):
                observed.append(kwargs.get("new_status") or args[-1])
                return original_cond(*args, **kwargs)

            def spy_update(*args, **kwargs):
                # update_status(tenant, pipeline, status, resources=None)
                if len(args) >= 3:
                    observed.append(args[2])
                return original_update(*args, **kwargs)

            env.repo.conditional_update_status = spy_cond
            env.repo.update_status = spy_update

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

            # ``provisioning`` must come first, the sub-stages appear in
            # order, and the final row is ``deployed`` (written via
            # ``finalize_deployment`` which bypasses the spies).
            assert observed[0] == "provisioning"
            assert "creating_resources" in observed
            assert "processing_nodes" in observed
            assert "building_asl" in observed
            assert "creating_state_machine" in observed
            assert "creating_event_rules" in observed
            assert "finalizing" in observed

            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "deployed"


class TestStaleVersionTokenExitsSilently:
    """a stale token must not provision anything."""

    def test_stale_token_returns_skipped_and_makes_no_resources(self) -> None:
        """

        The API is presumed to have rotated the token between the async
        invoke and the Deploy Lambda picking the event up. The handler
        must exit silently and leave AWS untouched.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email"])
            _seed_initializing_pipeline(env.repo, version_token=uuid.uuid4().hex)

            result = deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": "00000000-0000-0000-0000-000000000000",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

            assert result["status"] == "skipped"
            assert result["reason"] == "lock_conflict"

            # Pipeline is still INITIALIZING and no resources were created.
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "initializing"

            lambda_client = boto3.client("lambda", region_name="us-east-1")
            fns = lambda_client.list_functions().get("Functions", [])
            assert fns == []

            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            sms = sfn_client.list_state_machines().get("stateMachines", [])
            assert sms == []


class TestRollbackOnTier2Failure:
    """Tier 2 failure rolls every created Lambda back."""

    def test_lambda_create_failure_after_three_rolls_back_all(self) -> None:
        """

        With four Lambdas desired, the 4th ``create_node_lambda`` call
        raises. The tracker must delete the three already-created Lambdas
        and the handler must flip the pipeline to ``FAILED`` with a
        populated ``deployment_error``.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import DeployError, deploy_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            nodes = [
                make_trigger_node("n_trigger1"),
                make_action_node("n_a", alias="a", node_type="send-email"),
                make_action_node("n_b", alias="b", node_type="send-email"),
                make_action_node("n_c", alias="c", node_type="send-email"),
                make_action_node("n_d", alias="d", node_type="send-email"),
            ]
            edges = [
                make_edge("e1", "n_trigger1", "n_a"),
                make_edge("e2", "n_a", "n_b"),
                make_edge("e3", "n_b", "n_c"),
                make_edge("e4", "n_c", "n_d"),
            ]
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            # Wrap the provisioner so the 4th CreateFunction fails.
            calls = {"count": 0}
            original_create = env.provisioner.create_node_lambda
            created_arns: list[str] = []

            def failing_create(pipeline_id, node, role_arn, s3_uri):
                calls["count"] += 1
                if calls["count"] >= 4:
                    raise ClientError(
                        error_response={
                            "Error": {
                                "Code": "InternalFailure",
                                "Message": "synthetic",
                            },
                            "ResponseMetadata": {"HTTPStatusCode": 500},
                        },
                        operation_name="CreateFunction",
                    )
                arn = original_create(pipeline_id, node, role_arn, s3_uri)
                created_arns.append(arn)
                return arn

            env.provisioner.create_node_lambda = failing_create

            with pytest.raises(DeployError):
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

            # Pipeline is FAILED with a populated deployment_error.
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "failed"
            assert pipeline.deployment_error is not None
            assert pipeline.deployment_error["code"] == "PIPE_PROVISION_GENERIC"
            assert pipeline.deployment_error["timestamp"]

            # Every Lambda that was created is now gone.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            for arn in created_arns:
                with pytest.raises(ClientError) as exc_info:
                    lambda_client.get_function(FunctionName=arn)
                assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"


# ---------------------------------------------------------------------------
# Tier-2 concurrency env tuning (deploy-time parallelism)
# ---------------------------------------------------------------------------


class TestDeployConcurrencyEnvConfig:
    """``DEPLOY_MAX_WORKERS`` / ``DEPLOY_MAX_RETRIES`` tune the Tier-2 fan-out.

    The helpers read env at call time and clamp to a safe range so a mis-set
    value can neither stall the deploy (0 workers / retries) nor hammer the
    Lambda control plane.
    """

    def test_max_workers_default_and_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pipelines.workers.deploy_pipeline.handler import _deploy_max_workers

        monkeypatch.delenv("DEPLOY_MAX_WORKERS", raising=False)
        assert _deploy_max_workers() == 10
        monkeypatch.setenv("DEPLOY_MAX_WORKERS", "24")
        assert _deploy_max_workers() == 24

    def test_max_workers_clamped_and_invalid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pipelines.workers.deploy_pipeline.handler import _deploy_max_workers

        monkeypatch.setenv("DEPLOY_MAX_WORKERS", "0")
        assert _deploy_max_workers() == 1  # floor
        monkeypatch.setenv("DEPLOY_MAX_WORKERS", "999")
        assert _deploy_max_workers() == 50  # ceiling
        monkeypatch.setenv("DEPLOY_MAX_WORKERS", "not-a-number")
        assert _deploy_max_workers() == 10  # falls back to default

    def test_max_retries_default_env_and_clamp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pipelines.workers.deploy_pipeline.handler import _deploy_max_retries

        monkeypatch.delenv("DEPLOY_MAX_RETRIES", raising=False)
        assert _deploy_max_retries() == 3
        monkeypatch.setenv("DEPLOY_MAX_RETRIES", "5")
        assert _deploy_max_retries() == 5
        monkeypatch.setenv("DEPLOY_MAX_RETRIES", "0")
        assert _deploy_max_retries() == 1  # floor
        monkeypatch.setenv("DEPLOY_MAX_RETRIES", "99")
        assert _deploy_max_retries() == 10  # ceiling


class TestMixedNodeVersionsFailClosed:
    """Artifact resolution is keyed by node type, so two instances of one
    node type at different versions would silently deploy one artifact for
    both. The deploy must fail loudly with ``PIPE_MIXED_NODE_VERSIONS``."""

    def test_build_node_version_map_raises_on_conflicting_versions(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import (
            DeployError,
            _build_node_version_map,
        )

        n1 = make_action_node("n_a1", alias="copy_a", node_type="s3-copy").model_copy(
            update={"version": "1.0.0"}
        )
        n2 = make_action_node("n_a2", alias="copy_b", node_type="s3-copy").model_copy(
            update={"version": "1.1.0"}
        )
        with pytest.raises(DeployError) as exc_info:
            _build_node_version_map([n1, n2])
        assert exc_info.value.code == "PIPE_MIXED_NODE_VERSIONS"

    def test_build_node_version_map_accepts_matching_versions(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import _build_node_version_map

        n1 = make_action_node("n_a1", alias="copy_a", node_type="s3-copy").model_copy(
            update={"version": "1.1.0"}
        )
        n2 = make_action_node("n_a2", alias="copy_b", node_type="s3-copy").model_copy(
            update={"version": "1.1.0"}
        )
        n3 = make_action_node("n_a3", alias="send", node_type="send-email")

        assert _build_node_version_map([n1, n2, n3]) == {
            "s3-copy": "1.1.0",
            "send-email": "1.0.0",  # unversioned nodes default to 1.0.0
        }

    def test_deploy_marks_pipeline_failed_on_mixed_versions(self) -> None:
        """The lock has already flipped the row to PROVISIONING when version
        conflicts are detected — the failure must route through
        ``_handle_failure`` (status=failed + deployment_error) instead of
        stranding the pipeline mid-deploy."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import (
                DeployError,
                deploy_pipeline,
            )

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            nodes = [
                make_trigger_node("n_trigger1"),
                make_action_node("n_send1", alias="send_a", node_type="send-email").model_copy(
                    update={"version": "1.0.0"}
                ),
                make_action_node("n_send2", alias="send_b", node_type="send-email").model_copy(
                    update={"version": "1.1.0"}
                ),
            ]
            edges = [
                make_edge("e1", "n_trigger1", "n_send1"),
                make_edge("e2", "n_send1", "n_send2"),
            ]
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            with pytest.raises(DeployError) as exc_info:
                deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": token,
                        "user_id": "user-1",
                    },
                    repo=env.repo,
                    provisioner=env.provisioner,
                    sfn_gen=env.sfn_gen,
                    events_client=env.events_client,
                    node_definitions=None,  # force version-map construction
                )

            assert exc_info.value.code == "PIPE_MIXED_NODE_VERSIONS"
            row = env.repo.get(TENANT, PIPELINE)
            assert row.status.value == "failed"
            assert row.deployment_error is not None
            assert row.deployment_error["code"] == "PIPE_MIXED_NODE_VERSIONS"


# ---------------------------------------------------------------------------
# Playback — the compiler manifest ships with every published version
# ---------------------------------------------------------------------------


class TestCompilerManifestOnDeploy:
    def test_deploy_persists_compiler_manifest_in_version_snapshot(self) -> None:
        """The version snapshot carries the immutable state→node manifest —
        Playback enrichment never recompiles historical definitions."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "user_id": "user-1",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

            pipeline = env.repo.get(TENANT, PIPELINE)
            version_row = env.repo.get_version(TENANT, PIPELINE, pipeline.current_version)
            assert version_row is not None
            snapshot = json.loads(version_row["snapshot"])
            manifest = snapshot["compiler_manifest"]

            assert manifest["manifest_version"] == 1
            assert manifest["pipeline_id"] == PIPELINE
            assert manifest["pipeline_version"] == pipeline.current_version
            assert manifest["sfn_definition_hash"]
            assert manifest["start_at"]

            # Both authored nodes resolve by their compiled state names.
            node_entries = {
                e["node_instance_id"]: e
                for e in manifest["states"].values()
                if e["state_kind"] == "node"
            }
            assert set(node_entries) == {"n_send1", "n_gen1"}
            assert node_entries["n_send1"]["node_type"] == "send-email"
            assert node_entries["n_gen1"]["alias"] == "image_gen"

            # The manifest covers the SHIPPED definition: every state in the
            # deployed state machine has an entry.
            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            sm = sfn_client.describe_state_machine(stateMachineArn=pipeline.state_machine_arn)
            from domain.compiler_manifest import walk_asl_states

            for state_name in walk_asl_states(json.loads(sm["definition"])):
                assert state_name in manifest["states"], state_name

    def test_snapshot_write_failure_fails_the_deploy(self) -> None:
        """Playback: a published version without its manifest is a deploy
        FAILURE — the previously best-effort snapshot write is now fatal."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            def _boom(**_kwargs):
                raise RuntimeError("simulated snapshot write failure")

            env.repo.create_version = _boom

            with pytest.raises(Exception, match="PIPE_VERSION_SNAPSHOT|snapshot"):
                deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": token,
                        "user_id": "user-1",
                    },
                    repo=env.repo,
                    provisioner=env.provisioner,
                    sfn_gen=env.sfn_gen,
                    events_client=env.events_client,
                    node_definitions=env.node_definitions,
                )


class TestCompilerManifestPlannedFromCompiledNodes:
    """Regression: the manifest must be planned from the nodes that produced the ASL.

    STEP 3 removes catalog-declared ``eventbridge`` nodes from
    ``non_trigger_nodes`` and then overlays the catalog's authoritative
    category/execution_pattern. The manifest step once called
    ``naming_plan(pipeline.configuration.nodes, ...)`` — the RAW persisted list —
    so it planned against a different graph than the one it was validating. The
    manifest is fail-closed, so on a pipeline where the two lists disagree that
    became a PIPE_COMPILER_MANIFEST failure: a deploy that works on main today
    would stop working.

    It disagrees in practice because the canvas persists every node as
    ``category="flow"`` / ``execution_pattern="lambda"`` (see
    ``_apply_catalog_classification``), so any conditional, approval, task-token
    or eventbridge node is reclassified before compiling.

    ``test_compiler_manifest.py`` could not catch this — its helper hands the same
    list to both calls, which is precisely the consistency the handler lacked. So
    this asserts the CALL, on the ordinary happy-path pipeline: whatever list
    reaches ``generate`` must also reach ``naming_plan``.
    """

    def test_naming_plan_receives_the_same_nodes_as_generate(self) -> None:
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = _seed_initializing_pipeline(env.repo)

            seen: dict[str, list] = {}
            real_generate = env.sfn_gen.generate
            real_naming_plan = env.sfn_gen.naming_plan

            def spy_generate(nodes, edges, settings, **kwargs):
                seen["generate"] = [n.instance_id for n in nodes]
                return real_generate(nodes, edges, settings, **kwargs)

            def spy_naming_plan(nodes, edges):
                seen["naming_plan"] = [n.instance_id for n in nodes]
                return real_naming_plan(nodes, edges)

            env.sfn_gen.generate = spy_generate  # type: ignore[method-assign]
            env.sfn_gen.naming_plan = spy_naming_plan  # type: ignore[method-assign]

            deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "user_id": "user-1",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

            assert "generate" in seen, "the compiler was never invoked"
            assert "naming_plan" in seen, "the manifest was never planned"
            # The precise regression: these were `non_trigger_nodes` vs
            # `pipeline.configuration.nodes` — the latter still carries the
            # trigger node, so the sets differed even on this simple pipeline.
            assert seen["naming_plan"] == seen["generate"], (
                "naming_plan was planned from a different node set than the ASL: "
                f"generate={seen['generate']} naming_plan={seen['naming_plan']}"
            )
            assert "n_trigger1" not in seen["naming_plan"]

            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.status.value == "deployed"


class TestValidationUsesTheParallelPlan:
    """The deploy worker validates with the pipeline's ``parallelBranches`` setting.

    Regression: the API validated a ``parallelBranches`` pipeline with the parallel
    plan, but the deploy worker called ``validate_graph`` without it, so the deploy of
    a fan-out the save had accepted failed with PIPE_032 (seen on a dev deployment).
    """

    def test_validate_graph_receives_parallel_branches(self) -> None:
        with mock_aws():
            import domain.validation as validation
            from domain.models import PipelineSettings

            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

            env = build_deploy_env(["send-email", "image-generation"])
            token = uuid.uuid4().hex
            env.repo.create(
                TENANT,
                make_pipeline(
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
                    settings=PipelineSettings(parallel_branches=True),
                ),
            )

            seen: dict[str, object] = {}
            real_validate_graph = validation.validate_graph

            def spy_validate_graph(nodes, edges, **kwargs):
                seen["parallel_branches"] = kwargs.get("parallel_branches")
                return real_validate_graph(nodes, edges, **kwargs)

            with patch.object(validation, "validate_graph", spy_validate_graph):
                deploy_pipeline(
                    {
                        "action": "deploy",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "version_token": token,
                        "user_id": "user-1",
                    },
                    repo=env.repo,
                    provisioner=env.provisioner,
                    sfn_gen=env.sfn_gen,
                    events_client=env.events_client,
                    node_definitions=env.node_definitions,
                )

            assert seen.get("parallel_branches") is True
