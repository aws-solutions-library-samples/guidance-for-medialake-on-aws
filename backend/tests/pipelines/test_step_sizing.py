"""Deploy applies a step's compute override.

- ``step_definition`` resolves each step's sizing from its node's ``compute`` block and
  its own override: a Lambda rung replaces the profile and the node's memory overrides,
  a Fargate or Batch override replaces the keys it sets;
- the sizing resolver and the manifest read that sizing, so a deploy with a ``VCPU_2``
  step converges: the second diff against what the first recorded is empty;
- a renamed step's function is replaced, not kept under its old name.
"""

from __future__ import annotations

from domain.incremental import compute_config_hash, compute_resource_diff
from domain.models import ExecutionPattern, NodeCategory, NodeConfig, StepCompute
from domain.resource_manifest import LambdaResourceEntry, ResourceManifest
from domain.runtime_config import runtime_configuration
from workers.deploy_pipeline.handler import _build_sizing_resolver
from workers.deploy_pipeline.step_sizing import step_definition

_EMBED = {
    "compute": {"type": "lambda", "profile": "VCPU_1", "timeout_seconds": 120},
    "memory_mb": 1769,
    "timeout_s": 120,
    "ephemeral_storage_mb": 512,
    "execution_pattern": "lambda",
}
_NORMALIZE = {
    "compute": {"type": "fargate", "vcpu": 4, "memory_mb": 8192, "timeout_seconds": 14400},
    "cpu_units": 4096,
    "memory_mb": 8192,
    "execution_pattern": "ecs_fargate",
}


def _node(alias: str = "embed_a", compute: StepCompute | None = None, **fields) -> NodeConfig:
    return NodeConfig(
        instance_id="n_a",
        node_type="generate-embeddings",
        alias=alias,
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="2.0.0",
        configuration={"modality": "image"},
        compute=compute,
        **fields,
    )


class TestStepDefinition:
    def test_no_override_is_the_entry_itself(self):
        assert step_definition(_EMBED, _node()) is _EMBED

    def test_a_lambda_rung_and_time_limit(self):
        entry = step_definition(
            _EMBED, _node(compute=StepCompute(type="lambda", profile="VCPU_2", timeout_seconds=300))
        )
        assert (entry["memory_mb"], entry["timeout_s"], entry["ephemeral_storage_mb"]) == (
            3538,
            300,
            2048,
        )
        assert _EMBED["memory_mb"] == 1769  # the entry is not mutated

    def test_a_time_limit_alone_keeps_the_node_profile(self):
        entry = step_definition(
            _EMBED, _node(compute=StepCompute(type="lambda", timeout_seconds=60))
        )
        assert (entry["memory_mb"], entry["timeout_s"]) == (1769, 60)

    def test_a_fargate_override_registers_its_own_size(self):
        """AC 21c: an Audio normalize step at vcpu 2 / 8 GiB is a 2048 / 8192 task."""
        entry = step_definition(
            _NORMALIZE, _node(compute=StepCompute(type="fargate", vcpu=2, memory_mb=8192))
        )
        assert (entry["cpu_units"], entry["memory_mb"]) == (2048, 8192)

    def test_an_override_that_no_longer_fits_keeps_the_node_sizing(self):
        entry = step_definition(_NORMALIZE, _node(compute=StepCompute(type="fargate", vcpu=3)))
        assert entry["cpu_units"] == 4096


def _manifest_for(node: NodeConfig, definitions: dict) -> ResourceManifest:
    """What the first deploy records for ``node``: the manifest the worker writes."""
    entry = step_definition(definitions[node.node_type], node)
    manifest = ResourceManifest(iam_role_arn="arn:role", sfn_arn="arn:sfn")
    manifest.lambdas[node.instance_id] = LambdaResourceEntry(
        arn=f"arn:aws:lambda:us-east-1:123:function:pipe-{node.alias}:1",
        node_instance_id=node.instance_id,
        node_type=node.node_type,
        version=node.version or "",
        code_sha256="sha",
        config_hash=compute_config_hash(runtime_configuration(node.configuration)),
        memory_size=int(entry.get("memory_mb", 1024)),
        timeout=int(entry.get("timeout_s", 300)),
        ephemeral_storage=int(entry.get("ephemeral_storage_mb") or 512),
    )
    return manifest


def _diff(manifest: ResourceManifest, node: NodeConfig, definitions: dict, **kwargs):
    return compute_resource_diff(
        manifest,
        [node],
        [],
        artifact_resolver=lambda _t: ("s3://b/k.zip", "sha"),
        env_builder=lambda _n: {},
        sfn_hash=lambda *_a: "sfn",
        trigger_pattern_hash=lambda _n: "pat",
        sizing_resolver=_build_sizing_resolver(definitions),
        **kwargs,
    )


class TestDeployConverges:
    def test_a_second_deploy_with_a_vcpu_2_step_changes_nothing(self):
        definitions = {"generate-embeddings": _EMBED}
        node = _node(compute=StepCompute(type="lambda", profile="VCPU_2"))
        manifest = _manifest_for(node, definitions)
        diff = _diff(manifest, node, definitions)
        assert diff.lambdas_to_update_code == {}
        assert diff.lambdas_to_create == []

    def test_a_new_override_reprovisions_the_function(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        diff = _diff(
            manifest, _node(compute=StepCompute(type="lambda", profile="VCPU_4")), definitions
        )
        assert list(diff.lambdas_to_update_code) == ["n_a"]


class TestRenameReplacesTheFunction:
    def test_a_renamed_step_is_created_anew_and_the_old_function_deleted(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(alias="embed_a"), definitions)
        renamed = _node(alias="embed_proxy")
        diff = _diff(manifest, renamed, definitions, name_resolver=lambda n: f"pipe-{n.alias}")
        assert [n.instance_id for n in diff.lambdas_to_create] == ["n_a"]
        assert diff.lambdas_to_delete == {"n_a": manifest.lambdas["n_a"].arn}

    def test_an_unchanged_name_is_left_alone(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        diff = _diff(manifest, _node(), definitions, name_resolver=lambda n: f"pipe-{n.alias}")
        assert diff.lambdas_to_create == [] and diff.lambdas_to_delete == {}


class TestSite:
    def test_every_entry_records_home_and_an_unknown_site_is_not_a_move(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        manifest.lambdas["n_a"].site = "home"
        assert _diff(manifest, _node(), definitions).lambdas_to_create == []
        manifest.lambdas["n_a"].site = ""
        assert _diff(manifest, _node(), definitions).lambdas_to_create == []

    def test_a_recorded_other_site_is_replaced(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        manifest.lambdas["n_a"].site = "edge-1"
        assert [n.instance_id for n in _diff(manifest, _node(), definitions).lambdas_to_create] == [
            "n_a"
        ]


class TestEphemeralStorage:
    def test_a_changed_ephemeral_size_alone_reprovisions(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        manifest.lambdas["n_a"].ephemeral_storage = 1024
        assert list(_diff(manifest, _node(), definitions).lambdas_to_update_code) == ["n_a"]

    def test_an_unrecorded_ephemeral_size_is_not_drift(self):
        definitions = {"generate-embeddings": _EMBED}
        manifest = _manifest_for(_node(), definitions)
        manifest.lambdas["n_a"].ephemeral_storage = 0
        assert _diff(manifest, _node(), definitions).lambdas_to_update_code == {}
