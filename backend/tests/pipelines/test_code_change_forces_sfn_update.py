"""A code-only change must dirty the ASL hash, because it republishes the Lambda.

`create_node_lambda` publishes an immutable Lambda VERSION and the compiled ASL
references the qualified ARN (`…:function:{name}:{n}`). So any node whose code
changed is guaranteed to end up with a DIFFERENT `Resource` than the one recorded
in the manifest.

`compute_resource_diff` runs before provisioning, so it can only predict those
ARNs. It used to predict them as "whatever the manifest already says", which for a
code-only change is the OLD qualifier — making the predicted definition identical
to the stored one, `sfn_needs_update` False, and `UpdateStateMachine` skipped. The
state machine then kept invoking the old immutable version, which is pinned to the
old code, forever.

Found in a real deployment. Rebuilding a container node's image changes nothing but
`code_sha256`, so every container-only fix landed in exactly this hole: the node
published version 2 carrying the corrected image while the deployed ASL still
pointed at `:1`, and the deploy reported `deployed` with no error. Worse, the
manifest then recorded the hash of the definition that was never shipped, so every
subsequent redeploy matched that fiction and short-circuited as a no-op.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from domain.incremental import compute_config_hash, compute_resource_diff
from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.resource_manifest import LambdaResourceEntry, ResourceManifest
from infra.sfn_generator import SfnDefinitionGenerator

_ROLE = "arn:aws:iam::1:role/pipe"
_SFN = "arn:aws:states:us-east-1:1:stateMachine/pipe"


def _node(instance_id: str, alias: str, node_type: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.1.0",
        configuration={},
    )


def _nodes() -> list[NodeConfig]:
    return [
        _node("n_meta", "image_metadata", "image-metadata"),
        _node("n_reg", "register_proxy", "representation-register"),
    ]


def _qualified(alias: str, version: int) -> str:
    return f"arn:aws:lambda:us-east-1:1:function:pipe-{alias}:{version}"


def _sfn_hash_fn():
    gen = SfnDefinitionGenerator()
    settings = PipelineSettings()

    def sfn_hash(hash_nodes, hash_edges, lambda_arns):
        asl = gen.generate(hash_nodes, hash_edges, settings, lambda_arns=lambda_arns)
        canonical = json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return sfn_hash


def _manifest(nodes: list[NodeConfig], edges: list, *, code_sha: str) -> ResourceManifest:
    sfn_hash = _sfn_hash_fn()
    manifest = ResourceManifest(iam_role_arn=_ROLE, sfn_arn=_SFN)
    arns = {n.alias: _qualified(n.alias, 1) for n in nodes}
    for node in nodes:
        manifest.lambdas[node.instance_id] = LambdaResourceEntry(
            arn=arns[node.alias],
            node_instance_id=node.instance_id,
            node_type=node.node_type,
            version=node.version,
            code_sha256=code_sha,
            config_hash=compute_config_hash(node.configuration),
        )
    manifest.sfn_definition_hash = sfn_hash(nodes, edges, arns)
    return manifest


def _diff(manifest: ResourceManifest, nodes: list[NodeConfig], edges: list, *, new_code_sha: str):
    return compute_resource_diff(
        manifest,
        nodes,
        edges,
        artifact_resolver=lambda _t: ("s3://b/k", new_code_sha),
        env_builder=lambda node: {"NODE_INSTANCE_ID": node.instance_id},
        sfn_hash=_sfn_hash_fn(),
        trigger_pattern_hash=lambda node: "pat",
    )


def test_no_change_needs_no_state_machine_update() -> None:
    """The control: an untouched pipeline must still be a no-op."""
    nodes, edges = _nodes(), []
    manifest = _manifest(nodes, edges, code_sha="sha-1")

    diff = _diff(manifest, nodes, edges, new_code_sha="sha-1")

    assert diff.lambdas_to_update_code == {}
    assert diff.sfn_needs_update is False


def test_a_code_only_change_forces_a_state_machine_update() -> None:
    """The regression: new code means a new published version means a new ASL.

    Without this, a container image rebuild — whose ONLY effect is a new
    `code_sha256` — leaves the state machine invoking the previous immutable
    version, so the rebuilt image never runs.
    """
    nodes, edges = _nodes(), []
    manifest = _manifest(nodes, edges, code_sha="sha-1")

    diff = _diff(manifest, nodes, edges, new_code_sha="sha-2-new-image-digest")

    # Both nodes are re-provisioned, so both will get a new qualified ARN.
    assert set(diff.lambdas_to_update_code) == {"n_meta", "n_reg"}
    assert diff.lambdas_unchanged == {}
    assert diff.sfn_needs_update is True, (
        "a code change republishes the Lambda and changes the ASL's Resource ARN, "
        "so the state machine MUST be updated; predicting the old qualified ARN "
        "here is what left pipelines pinned to a stale immutable version"
    )


def test_a_code_change_to_one_node_still_forces_an_update() -> None:
    """A single changed node is enough — the others keep their ARNs."""
    nodes, edges = _nodes(), []
    manifest = _manifest(nodes, edges, code_sha="sha-1")

    # Only n_meta's artifact hash moves.
    def artifact_resolver(node_type: str) -> tuple[str, str]:
        return ("s3://b/k", "sha-2" if node_type == "image-metadata" else "sha-1")

    diff = compute_resource_diff(
        manifest,
        nodes,
        edges,
        artifact_resolver=artifact_resolver,
        env_builder=lambda node: {"NODE_INSTANCE_ID": node.instance_id},
        sfn_hash=_sfn_hash_fn(),
        trigger_pattern_hash=lambda node: "pat",
    )

    assert set(diff.lambdas_to_update_code) == {"n_meta"}
    assert set(diff.lambdas_unchanged) == {"n_reg"}
    assert diff.sfn_needs_update is True


def test_the_placeholder_is_deterministic() -> None:
    """Two identical diffs must agree, or the hash is not a change detector."""
    nodes, edges = _nodes(), []

    hashes = set()
    for _ in range(2):
        manifest = _manifest(nodes, edges, code_sha="sha-1")
        diff = _diff(manifest, nodes, edges, new_code_sha="sha-2")
        hashes.add(diff.sfn_needs_update)
    assert hashes == {True}


@pytest.mark.parametrize("changed", [True, False])
def test_update_decision_matches_whether_code_changed(changed: bool) -> None:
    nodes, edges = _nodes(), []
    manifest = _manifest(nodes, edges, code_sha="sha-1")
    diff = _diff(manifest, nodes, edges, new_code_sha="sha-2" if changed else "sha-1")
    assert diff.sfn_needs_update is changed
