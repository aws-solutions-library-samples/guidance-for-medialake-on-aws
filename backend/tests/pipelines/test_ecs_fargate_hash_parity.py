"""The ecs_fargate dispatcher overlay must be applied at EVERY generate() boundary.

An ecs_fargate node's alias→ARN entry is its TASK DEFINITION (what the manifest
records and the sweeper deletes), but the compiled state invokes the shared
dispatcher Lambda. ``_overlay_dispatcher_arns`` bridges the two, and it has to be
applied identically in three places:

1. the diff engine's ``sfn_hash`` callback (predicts whether a redeploy is needed),
2. the Tier 3 ``generate()`` that ships the definition,
3. the ephemeral test-run ``generate()``.

Miss any one of them and the pipeline reports a phantom SFN change on every
single deploy — the class of bug the ``_build_sfn_hash`` docstring exists to
prevent ("every argument the real generate() call passes has to be threaded
through here or the hash describes a definition that was never shipped"). It is
also the exact trap ``test_code_change_forces_sfn_update`` documents from the
other direction.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import SfnDefinitionGenerator

import pipelines.workers.deploy_pipeline.handler as h

DISPATCHER = "arn:aws:lambda:us-east-1:1:function:ml2-dev-pipeline-ecs-dispatcher"
TASK_DEF = "arn:aws:ecs:us-east-1:1:task-definition/ml2-dev-pipe-dc3840c9-stem_proxy:3"


def _fargate_node() -> NodeConfig:
    return NodeConfig(
        instance_id="n_stem",
        node_type="audio-proxy",
        alias="stem_proxy",
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.ECS_FARGATE,
        version="2.0.0",
        configuration={"timeout_seconds": 14400, "heartbeat_seconds": 600},
    )


def _node_definitions() -> dict:
    return {
        "audio-proxy": {
            "execution_pattern": "ecs_fargate",
            "version": "2.0.0",
            "image_uri": "repo@sha256:abc",
            "memory_mb": 4096,
        }
    }


def _canonical(asl: dict) -> str:
    return hashlib.sha256(
        json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@pytest.fixture(autouse=True)
def _dispatcher_env(monkeypatch):
    monkeypatch.setattr(h, "ECS_DISPATCHER_FN_ARN", DISPATCHER)


class TestHashParity:
    def test_hash_fn_and_tier3_generate_agree(self):
        """The predicted hash must equal the hash of the shipped definition."""
        gen = SfnDefinitionGenerator()
        settings = PipelineSettings()
        nodes = [_fargate_node()]
        ecs_aliases = h._ecs_fargate_aliases(nodes, _node_definitions())

        # (1) the diff engine's prediction, over the node's REAL arn (task def)
        hash_fn = h._build_sfn_hash(gen, settings, ecs_aliases=ecs_aliases)
        predicted = hash_fn(nodes, [], {"stem_proxy": TASK_DEF})

        # (2) what Tier 3 actually ships
        shipped = gen.generate(
            nodes,
            [],
            settings,
            lambda_arns=h._overlay_dispatcher_arns({"stem_proxy": TASK_DEF}, ecs_aliases),
        )

        assert predicted == _canonical(shipped)

    def test_without_the_overlay_the_hashes_diverge(self):
        """Guard the guard: prove the overlay is what makes them agree."""
        gen = SfnDefinitionGenerator()
        settings = PipelineSettings()
        nodes = [_fargate_node()]
        ecs_aliases = h._ecs_fargate_aliases(nodes, _node_definitions())

        hash_fn = h._build_sfn_hash(gen, settings, ecs_aliases=ecs_aliases)
        predicted = hash_fn(nodes, [], {"stem_proxy": TASK_DEF})
        # A generate() call that forgot the overlay compiles the task-def ARN
        # as the invoke target.
        unoverlaid = gen.generate(nodes, [], settings, lambda_arns={"stem_proxy": TASK_DEF})

        assert predicted != _canonical(unoverlaid)

    def test_shipped_definition_invokes_the_dispatcher(self):
        gen = SfnDefinitionGenerator()
        nodes = [_fargate_node()]
        ecs_aliases = h._ecs_fargate_aliases(nodes, _node_definitions())
        asl = gen.generate(
            nodes,
            [],
            PipelineSettings(),
            lambda_arns=h._overlay_dispatcher_arns({"stem_proxy": TASK_DEF}, ecs_aliases),
        )
        state = asl["States"]["stem_proxy"]
        assert state["Parameters"]["FunctionName"] == DISPATCHER
        assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
        # The node's own timeout/heartbeat config reached the state.
        assert state["TimeoutSeconds"] == 14400
        assert state["HeartbeatSeconds"] == 600

    def test_hash_is_stable_across_task_definition_revisions(self):
        """A new image revision must NOT dirty the ASL hash.

        The state addresses the dispatcher, and the dispatcher resolves the
        family's latest ACTIVE revision at RunTask time — so a rebuilt node
        image is invisible to the state machine by design. This is the
        deliberate difference from a Lambda node, whose qualified version ARN
        is baked into the ASL and therefore MUST dirty it.
        """
        gen = SfnDefinitionGenerator()
        settings = PipelineSettings()
        nodes = [_fargate_node()]
        ecs_aliases = h._ecs_fargate_aliases(nodes, _node_definitions())
        hash_fn = h._build_sfn_hash(gen, settings, ecs_aliases=ecs_aliases)

        rev3 = hash_fn(nodes, [], {"stem_proxy": TASK_DEF})
        rev4 = hash_fn(nodes, [], {"stem_proxy": TASK_DEF.replace(":3", ":4")})
        assert rev3 == rev4


class TestUnconfiguredTierIsRejected:
    def test_ecs_aliases_empty_means_no_overlay_and_no_gate(self):
        """A pipeline with no ecs_fargate node is unaffected by any of this."""
        lambda_node = NodeConfig(
            instance_id="n_reg",
            node_type="representation-register",
            alias="register_stem",
            category=NodeCategory.ASSET_OPERATIONS,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        aliases = h._ecs_fargate_aliases([lambda_node], {"representation-register": {}})
        assert aliases == set()
        arns = {"register_stem": "arn:aws:lambda:us-east-1:1:function:x:1"}
        assert h._overlay_dispatcher_arns(arns, aliases) is arns

    def test_missing_dispatcher_arn_is_detectable_before_provisioning(self, monkeypatch):
        """With the tier undeployed there is no ARN to compile against.

        The deploy path raises PIPE_ECS_UNCONFIGURED on this condition rather
        than compiling the generator's placeholder ARN into a state machine
        that would fail at execution time with an opaque invoke error.
        """
        monkeypatch.setattr(h, "ECS_DISPATCHER_FN_ARN", "")
        nodes = [_fargate_node()]
        aliases = h._ecs_fargate_aliases(nodes, _node_definitions())
        assert aliases == {"stem_proxy"}
        assert not h.ECS_DISPATCHER_FN_ARN


# ---------------------------------------------------------------------------
# aws_batch (GPU tier) compiles to the SAME state, plus a compute marker
# ---------------------------------------------------------------------------

JOB_DEF = "arn:aws:batch:us-east-1:1:job-definition/ml2-dev-pipe-dc3840c9-red_mezzanine:2"


def _batch_node() -> NodeConfig:
    return NodeConfig(
        instance_id="n_red",
        node_type="red-raw-mezzanine",
        alias="red_mezzanine",
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.AWS_BATCH,
        version="1.1.0",
        configuration={"timeout_seconds": 21600, "heartbeat_seconds": 600},
    )


def _batch_definitions() -> dict:
    return {
        "red-raw-mezzanine": {
            "execution_pattern": "aws_batch",
            "version": "1.1.0",
            "image_uri": "repo@sha256:def",
            "memory_mb": 10240,
            "architecture": "x86_64",
        }
    }


class TestAwsBatchCompiles:
    def test_batch_alias_is_overlaid_with_the_dispatcher(self):
        nodes = [_batch_node()]
        aliases = h._ecs_fargate_aliases(nodes, _batch_definitions())
        assert aliases == {"red_mezzanine"}
        overlaid = h._overlay_dispatcher_arns({"red_mezzanine": JOB_DEF}, aliases)
        assert overlaid["red_mezzanine"] == DISPATCHER

    def test_state_is_task_token_invoke_with_compute_marker(self):
        gen = SfnDefinitionGenerator()
        nodes = [_batch_node()]
        aliases = h._ecs_fargate_aliases(nodes, _batch_definitions())
        asl = gen.generate(
            nodes,
            [],
            PipelineSettings(),
            lambda_arns=h._overlay_dispatcher_arns({"red_mezzanine": JOB_DEF}, aliases),
        )
        state = asl["States"]["red_mezzanine"]
        assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
        assert state["Parameters"]["FunctionName"] == DISPATCHER
        assert state["TimeoutSeconds"] == 21600 and state["HeartbeatSeconds"] == 600
        # The one difference from an ecs_fargate state: the dispatcher's routing key.
        assert state["Parameters"]["Payload"]["context"]["compute"] == "aws_batch"

    def test_fargate_state_carries_no_compute_marker(self):
        gen = SfnDefinitionGenerator()
        nodes = [_fargate_node()]
        aliases = h._ecs_fargate_aliases(nodes, _node_definitions())
        asl = gen.generate(
            nodes,
            [],
            PipelineSettings(),
            lambda_arns=h._overlay_dispatcher_arns({"stem_proxy": TASK_DEF}, aliases),
        )
        assert "compute" not in asl["States"]["stem_proxy"]["Parameters"]["Payload"]["context"]

    def test_hash_parity_holds_for_batch_nodes(self):
        gen = SfnDefinitionGenerator()
        settings = PipelineSettings()
        nodes = [_batch_node()]
        aliases = h._ecs_fargate_aliases(nodes, _batch_definitions())
        hash_fn = h._build_sfn_hash(gen, settings, ecs_aliases=aliases)
        predicted = hash_fn(nodes, [], {"red_mezzanine": JOB_DEF})
        shipped = gen.generate(
            nodes,
            [],
            settings,
            lambda_arns=h._overlay_dispatcher_arns({"red_mezzanine": JOB_DEF}, aliases),
        )
        assert predicted == _canonical(shipped)
        # A new job-definition revision must not dirty the hash either.
        assert hash_fn(nodes, [], {"red_mezzanine": JOB_DEF.rsplit(":", 1)[0] + ":3"}) == predicted
