"""A deploy applies the pipeline's settings (moto).

Before this, ``settings.max_concurrent_executions`` never reached the trigger
(it read the first trigger node's config, default 40) and ``retry_attempts`` /
``timeout`` never reached the state machine.
"""

from __future__ import annotations

import json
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
PIPELINE = "pipe-settings-001"


def _seed(repo, settings, *, trigger_config: dict | None = None) -> str:
    token = uuid.uuid4().hex
    trigger = make_trigger_node("n_trigger1")
    if trigger_config:
        trigger.configuration.update(trigger_config)
    nodes = [
        trigger,
        make_action_node("n_send1", alias="send_email", node_type="send-email"),
    ]
    repo.create(
        TENANT,
        make_pipeline(
            PIPELINE,
            TENANT,
            status="initializing",
            version_token=token,
            nodes=nodes,
            edges=[make_edge("e1", "n_trigger1", "n_send1")],
            settings=settings,
        ),
    )
    return token


def _deploy(settings, *, trigger_config: dict | None = None) -> dict:
    """Deploy one pipeline; return what reached the trigger and the state machine."""
    from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

    env = build_deploy_env(["send-email"])
    token = _seed(env.repo, settings, trigger_config=trigger_config)
    captured: dict = {}
    original = env.provisioner.create_trigger_resources

    def _spy(*args, **kwargs):
        captured["env"] = kwargs.get("trigger_lambda_env", {})
        captured["max_concurrent_executions"] = kwargs.get("max_concurrent_executions")
        return original(*args, **kwargs)

    env.provisioner.create_trigger_resources = _spy
    deploy_pipeline(
        {"action": "deploy", "pipeline_id": PIPELINE, "tenant_id": TENANT, "version_token": token},
        repo=env.repo,
        provisioner=env.provisioner,
        sfn_gen=env.sfn_gen,
        events_client=env.events_client,
        node_definitions=env.node_definitions,
    )
    manifest = env.repo.get(TENANT, PIPELINE).resource_manifest
    definition = boto3.client("stepfunctions", region_name="us-east-1").describe_state_machine(
        stateMachineArn=manifest["sfn_arn"]
    )["definition"]
    captured["asl"] = json.loads(definition)
    return captured


class TestConcurrencySettingReachesTheTrigger:
    def test_the_pipeline_setting_is_deployed(self) -> None:
        from domain.models import PipelineSettings

        with mock_aws():
            got = _deploy(PipelineSettings(max_concurrent_executions=10))

        assert got["env"]["MAX_CONCURRENT_EXECUTIONS"] == "10"
        assert got["max_concurrent_executions"] == 10

    def test_a_trigger_nodes_own_cap_lowers_it(self) -> None:
        from domain.models import PipelineSettings

        with mock_aws():
            got = _deploy(
                PipelineSettings(max_concurrent_executions=10),
                trigger_config={"max_concurrent_executions": 3},
            )

        assert got["env"]["MAX_CONCURRENT_EXECUTIONS"] == "3"
        assert got["max_concurrent_executions"] == 3

    def test_a_trigger_cap_of_zero_means_none_of_its_own(self) -> None:
        from domain.models import PipelineSettings

        with mock_aws():
            got = _deploy(
                PipelineSettings(max_concurrent_executions=10),
                trigger_config={"max_concurrent_executions": 0},
            )

        assert got["env"]["MAX_CONCURRENT_EXECUTIONS"] == "10"


class TestRunSettingsReachTheStateMachine:
    def test_retry_attempts_and_timeout_are_compiled(self) -> None:
        from domain.models import PipelineSettings

        with mock_aws():
            got = _deploy(PipelineSettings(retry_attempts=1, timeout=900))

        asl = got["asl"]
        assert asl["TimeoutSeconds"] == 900
        task = asl["States"]["send_email"]
        generic = next(r for r in task["Retry"] if "States.TaskFailed" in r["ErrorEquals"])
        assert generic["MaxAttempts"] == 1

    def test_defaults_compile_no_deadline(self) -> None:
        from domain.models import PipelineSettings

        with mock_aws():
            got = _deploy(PipelineSettings())

        assert "TimeoutSeconds" not in got["asl"]
