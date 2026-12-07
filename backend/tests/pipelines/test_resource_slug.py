"""Frozen per-pipeline resource slug — renames never move deployed resources.

Per-pipeline AWS resources (state machine, node Lambdas, roles, queues, rules)
carry a console-friendly slug of the pipeline's name. Update paths address
existing resources by REBUILDING their names, so the slug must not follow the
live display name: a renamed pipeline would redeploy against Lambdas and roles
that do not exist. The slug is frozen at first deploy (``resource_slug``),
recovered from the deployed state machine for pipelines that predate the
field, and released on undeploy.
"""

from __future__ import annotations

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
    PIPELINES_TABLE,
    REGION,
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TENANT = "tenant-a"
PIPELINE = "dc3840c9-50d6-47cc-a388-e977b329dc63"
ORIGINAL_NAME = "Sports Review: Q3 (v2)"
ORIGINAL_SLUG = "Sports-Review-Q3-v2"


def _seed(repo, name: str = ORIGINAL_NAME) -> str:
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
    pipeline.name = name
    repo.create(TENANT, pipeline)
    return token


def _deploy(env, token: str) -> dict:
    from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

    return deploy_pipeline(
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


def _rename_and_arm_redeploy(env, new_name: str) -> str:
    """Rename the pipeline, change a node's config, and re-arm the deploy lock."""
    pipeline = env.repo.get(TENANT, PIPELINE)
    old_name = pipeline.name
    pipeline.name = new_name
    for node in pipeline.configuration.nodes:
        if node.alias == "send_email":
            node.configuration = {"subject": "changed"}  # forces a Lambda update
    env.repo.update(TENANT, pipeline, renamed_from=old_name)
    # Status and token are deploy-owned; update() never writes them. Take the
    # lock the way the redeploy route does.
    token = uuid.uuid4().hex
    env.repo.conditional_update_status(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        expected_token=pipeline.version_token or "",
        expected_status=pipeline.status.value,
        new_status="initializing",
        new_version_token=token,
    )
    return token


def _function_names() -> set[str]:
    client = boto3.client("lambda", region_name=REGION)
    return {f["FunctionName"] for f in client.list_functions()["Functions"]}


class TestFrozenSlugOnDeploy:
    def test_first_deploy_freezes_slug_from_display_name(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            assert _deploy(env, _seed(env.repo))["status"] == "deployed"

            pipeline = env.repo.get(TENANT, PIPELINE)
            assert pipeline.resource_slug == ORIGINAL_SLUG
            assert ORIGINAL_SLUG in pipeline.state_machine_arn
            assert all(ORIGINAL_SLUG in arn for arn in pipeline.lambda_arns.values())

    def test_rename_then_redeploy_keeps_addressing_same_resources(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, _seed(env.repo))
            before = env.repo.get(TENANT, PIPELINE)
            functions_before = _function_names()

            token = _rename_and_arm_redeploy(env, "Totally Different Name!")
            assert _deploy(env, token)["status"] == "deployed"

            after = env.repo.get(TENANT, PIPELINE)
            assert after.name == "Totally Different Name!"
            assert after.resource_slug == ORIGINAL_SLUG
            assert after.state_machine_arn == before.state_machine_arn
            assert _strip_versions(after.lambda_arns) == _strip_versions(before.lambda_arns)
            # No new functions were minted under the new name (no orphans).
            assert _function_names() == functions_before
            assert not any("Totally" in name for name in _function_names())

    def test_legacy_deployment_slug_recovered_from_state_machine(self) -> None:
        """A pipeline deployed before ``resource_slug`` existed, then renamed,
        must redeploy against its existing resources — the slug comes from the
        deployed state machine, not the new display name."""
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, _seed(env.repo))
            before = env.repo.get(TENANT, PIPELINE)
            functions_before = _function_names()
            _drop_resource_slug()
            assert env.repo.get(TENANT, PIPELINE).resource_slug is None

            token = _rename_and_arm_redeploy(env, "Renamed Since Deploy")
            assert _deploy(env, token)["status"] == "deployed"

            after = env.repo.get(TENANT, PIPELINE)
            assert after.resource_slug == ORIGINAL_SLUG
            assert _strip_versions(after.lambda_arns) == _strip_versions(before.lambda_arns)
            assert _function_names() == functions_before

    def test_slug_write_failure_does_not_strand_the_deploy(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            token = _seed(env.repo)

            def _boom(*_a, **_kw):
                raise RuntimeError("throttled")

            env.repo.ensure_resource_slug = _boom
            assert _deploy(env, token)["status"] == "deployed"
            pipeline = env.repo.get(TENANT, PIPELINE)
            assert ORIGINAL_SLUG in pipeline.state_machine_arn
            assert pipeline.resource_slug is None  # persisted on a later deploy


class TestRepositorySlug:
    def test_ensure_resource_slug_is_write_once(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            assert env.repo.ensure_resource_slug(TENANT, PIPELINE, "first") == "first"
            assert env.repo.ensure_resource_slug(TENANT, PIPELINE, "second") == "first"
            assert env.repo.get(TENANT, PIPELINE).resource_slug == "first"

    def test_empty_slug_is_frozen_too(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            assert env.repo.ensure_resource_slug(TENANT, PIPELINE, "") == ""
            assert env.repo.ensure_resource_slug(TENANT, PIPELINE, "later") == ""
            # And survives a full-item rewrite.
            pipeline = env.repo.get(TENANT, PIPELINE)
            env.repo.update(TENANT, pipeline)
            assert env.repo.get(TENANT, PIPELINE).resource_slug == ""

    def test_clear_deployment_releases_slug(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            env.repo.ensure_resource_slug(TENANT, PIPELINE, ORIGINAL_SLUG)
            env.repo.clear_deployment(
                TENANT, PIPELINE, new_status="draft", new_version_token=uuid.uuid4().hex
            )
            assert env.repo.get(TENANT, PIPELINE).resource_slug is None


def _drop_resource_slug() -> None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
    table.update_item(
        Key={"PK": f"TENANT#{TENANT}", "SK": f"PIPELINE#{PIPELINE}"},
        UpdateExpression="REMOVE resource_slug",
    )


def _strip_versions(arns: dict[str, str]) -> dict[str, str]:
    """Drop a trailing ``:{version}`` qualifier — publishing a new version on
    update is expected; addressing a different function is not."""
    out = {}
    for alias, arn in arns.items():
        parts = arn.split(":")
        out[alias] = ":".join(parts[:7])
    return out
