"""Re-profiling a node must actually reach the deployed Lambda.

`memory_size` and `timeout` were written into every `LambdaResourceEntry` on every
deploy and read back NOWHERE — `compute_resource_diff` compared only
`code_sha256`, `config_hash` and `layers_hash`. So changing a node's catalog
`lambda_profile` left code, user config and layers byte-identical, the diff
returned the node as UNCHANGED, no AWS call was made, and the deploy reported
success having changed nothing. The fields were write-only.

That was measurable rather than theoretical: `frame-extract-plan`, `shot-plan` and
`face-plan` sat on the API profile (256 MB, ~0.15 vCPU) where ~8 s per fresh
container went on boto3 client construction, credential resolution and TLS
handshakes — 5.3 s before the handler produced anything and 4.0 s after it had
finished, against a 200 ms init. Re-profiling them was the fix and it was
unappliable.

Two properties matter, and the second is the subtle one:

* the diff must NOTICE a sizing change;
* it must route it through the code-update bucket, because that is the only path
  that calls `create_node_lambda` (the full reconcile, and the only caller that
  passes memory/timeout at all) and therefore the only path that publishes a new
  Lambda version. A published version is an immutable snapshot of code AND
  configuration — memory and timeout included — and the compiled ASL pins the
  qualified ARN. Resizing `$LATEST` without publishing would leave the state
  machine invoking the old version at the old memory forever.

That second failure mode is the one this repo has now hit three times: once for
container image rebuilds (see `test_code_change_forces_sfn_update.py`), once for
platform layer bumps (`layers_hash`), and once here.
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

#: What the API profile resolved to, and what BACKGROUND resolves to. The real
#: numbers, so a reader can see the change these tests describe is the one that
#: was actually made to the analysis planners.
_API = (512, 35)
_BACKGROUND = (1024, 300)


def _node(instance_id: str, alias: str, node_type: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.0.0",
        configuration={},
    )


def _nodes() -> list[NodeConfig]:
    return [
        _node("n_extract_plan", "extract_plan", "frame-extract-plan"),
        _node("n_shot_plan", "shot_plan", "shot-plan"),
    ]


def _sfn_hash_fn():
    gen = SfnDefinitionGenerator()
    settings = PipelineSettings()

    def sfn_hash(hash_nodes, hash_edges, lambda_arns):
        asl = gen.generate(hash_nodes, hash_edges, settings, lambda_arns=lambda_arns)
        canonical = json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return sfn_hash


def _manifest(
    nodes: list[NodeConfig],
    edges: list,
    *,
    sizing: tuple[int, int] = _API,
    omit_sizing: bool = False,
) -> ResourceManifest:
    """A manifest recording ``sizing`` for every node.

    ``omit_sizing`` leaves the fields at their dataclass defaults, standing in for
    a manifest written before the diff compared them.
    """
    sfn_hash = _sfn_hash_fn()
    manifest = ResourceManifest(iam_role_arn=_ROLE, sfn_arn=_SFN)
    arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:pipe-{n.alias}:1" for n in nodes}
    for node in nodes:
        extra = {} if omit_sizing else {"memory_size": sizing[0], "timeout": sizing[1]}
        manifest.lambdas[node.instance_id] = LambdaResourceEntry(
            arn=arns[node.alias],
            node_instance_id=node.instance_id,
            node_type=node.node_type,
            version=node.version,
            code_sha256="sha-1",
            config_hash=compute_config_hash(node.configuration),
            **extra,
        )
    manifest.sfn_definition_hash = sfn_hash(nodes, edges, arns)
    return manifest


def _diff(
    manifest: ResourceManifest,
    nodes: list[NodeConfig],
    edges: list,
    *,
    desired_sizing: tuple[int, int] | None,
):
    """Diff with code/config/layers deliberately held identical.

    Sizing is therefore the ONLY dimension that can move, which is what makes a
    failure here unambiguous.
    """
    kwargs = {}
    if desired_sizing is not None:
        kwargs["sizing_resolver"] = lambda _node: desired_sizing
    return compute_resource_diff(
        manifest,
        nodes,
        edges,
        artifact_resolver=lambda _t: ("s3://b/k", "sha-1"),
        env_builder=lambda node: {"NODE_INSTANCE_ID": node.instance_id},
        sfn_hash=_sfn_hash_fn(),
        trigger_pattern_hash=lambda _node: "pat",
        **kwargs,
    )


class TestTheDiffNoticesASizingChange:
    def test_a_memory_change_is_not_reported_as_unchanged(self) -> None:
        """The regression, stated plainly."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_API)

        diff = _diff(manifest, nodes, edges, desired_sizing=_BACKGROUND)

        assert diff.lambdas_unchanged == {}, (
            "a node whose profile moved from API to BACKGROUND was classified "
            "unchanged, so no AWS call was made and the deploy silently kept the "
            "old memory"
        )
        assert set(diff.lambdas_to_update_code) == {"n_extract_plan", "n_shot_plan"}
        assert diff.has_changes is True

    def test_a_timeout_only_change_is_detected(self) -> None:
        """Same memory, different timeout. Both halves of the tuple count."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=(1024, 300))

        diff = _diff(manifest, nodes, edges, desired_sizing=(1024, 900))

        assert set(diff.lambdas_to_update_code) == {"n_extract_plan", "n_shot_plan"}
        assert diff.lambdas_unchanged == {}

    def test_a_memory_only_change_is_detected(self) -> None:
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=(1024, 300))

        diff = _diff(manifest, nodes, edges, desired_sizing=(3538, 300))

        assert set(diff.lambdas_to_update_code) == {"n_extract_plan", "n_shot_plan"}

    def test_identical_sizing_is_still_a_no_op(self) -> None:
        """The control. Without this, the fix would just reconcile everything on
        every deploy and the "unchanged" bucket would stop meaning anything."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_BACKGROUND)

        diff = _diff(manifest, nodes, edges, desired_sizing=_BACKGROUND)

        assert set(diff.lambdas_unchanged) == {"n_extract_plan", "n_shot_plan"}
        assert diff.lambdas_to_update_code == {}
        assert diff.sfn_needs_update is False

    def test_only_the_resized_node_is_reconciled(self) -> None:
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_BACKGROUND)

        def sizing_resolver(node):
            return (3538, 300) if node.node_type == "frame-extract-plan" else _BACKGROUND

        diff = compute_resource_diff(
            manifest,
            nodes,
            edges,
            artifact_resolver=lambda _t: ("s3://b/k", "sha-1"),
            env_builder=lambda node: {"NODE_INSTANCE_ID": node.instance_id},
            sfn_hash=_sfn_hash_fn(),
            trigger_pattern_hash=lambda _node: "pat",
            sizing_resolver=sizing_resolver,
        )

        assert set(diff.lambdas_to_update_code) == {"n_extract_plan"}
        assert set(diff.lambdas_unchanged) == {"n_shot_plan"}


class TestASizingChangeRepointsTheStateMachine:
    """The subtle half: noticing is not enough.

    `create_node_lambda` publishes a new immutable version and the ASL pins the
    qualified ARN, so a resized node ends up with a DIFFERENT `Resource` than the
    manifest recorded. If the diff predicted the old qualifier the definition would
    come out byte-identical, `UpdateStateMachine` would be skipped, and the state
    machine would keep invoking the old version — which still carries the OLD
    memory, because a published version snapshots configuration too.
    """

    def test_a_sizing_change_dirties_the_asl_hash(self) -> None:
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_API)

        diff = _diff(manifest, nodes, edges, desired_sizing=_BACKGROUND)

        assert diff.sfn_needs_update is True, (
            "a resized node is republished at a new qualified ARN, so the state "
            "machine MUST be updated or it keeps invoking the old version at the "
            "old memory"
        )

    def test_a_sizing_change_routes_through_the_full_reconcile_bucket(self) -> None:
        """Not the config bucket. `update_lambda_configuration` would resize
        `$LATEST` without publishing, which the ASL never sees; and only
        `create_node_lambda` is passed memory/timeout at all."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_API)

        diff = _diff(manifest, nodes, edges, desired_sizing=_BACKGROUND)

        assert set(diff.lambdas_to_update_code) == {"n_extract_plan", "n_shot_plan"}
        assert diff.lambdas_to_update_config == {}, (
            "the config bucket pushes env vars only and does not publish a version"
        )


class TestBackwardCompatibility:
    def test_omitting_the_resolver_compares_no_sizing(self) -> None:
        """Every existing caller and test omits `sizing_resolver`; none of them
        should start seeing reconciles."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=_API)

        diff = _diff(manifest, nodes, edges, desired_sizing=None)

        assert set(diff.lambdas_unchanged) == {"n_extract_plan", "n_shot_plan"}
        assert diff.lambdas_to_update_code == {}

    def test_a_manifest_without_sizing_matches_the_background_default(self) -> None:
        """A manifest written before the fields were compared reads back as
        1024/300. A node genuinely on BACKGROUND must therefore NOT be reconciled
        — otherwise the first deploy after this change churns every Lambda in the
        account for no reason.
        """
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, omit_sizing=True)

        diff = _diff(manifest, nodes, edges, desired_sizing=_BACKGROUND)

        assert set(diff.lambdas_unchanged) == {"n_extract_plan", "n_shot_plan"}

    def test_a_manifest_without_sizing_still_corrects_a_non_background_node(
        self,
    ) -> None:
        """The other side of that default: a node that is NOT on BACKGROUND is
        picked up exactly once and recorded correctly from then on."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, omit_sizing=True)

        diff = _diff(manifest, nodes, edges, desired_sizing=_API)

        assert set(diff.lambdas_to_update_code) == {"n_extract_plan", "n_shot_plan"}


class TestTheResolverContract:
    @pytest.mark.parametrize("desired", [(512, 35), (1024, 300), (1769, 300), (10240, 900)])
    def test_any_rung_of_the_ladder_round_trips(self, desired) -> None:
        """A manifest recording exactly what the resolver returns is a no-op, for
        every profile — so adding a rung cannot introduce a permanent reconcile
        loop where every deploy re-applies the same size."""
        nodes, edges = _nodes(), []
        manifest = _manifest(nodes, edges, sizing=desired)

        diff = _diff(manifest, nodes, edges, desired_sizing=desired)

        assert diff.lambdas_to_update_code == {}
        assert set(diff.lambdas_unchanged) == {"n_extract_plan", "n_shot_plan"}
