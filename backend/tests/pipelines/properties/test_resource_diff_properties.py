"""Property tests for :func:`domain.incremental.compute_resource_diff`.

Covers:
    * Lambda partition on existing manifest.
    * Lambda partition on desired nodes.
    * No-op redeploy when inputs are unchanged.
    * Single-config change produces a single
      entry in ``lambdas_to_update_config``.
    * Determinism under input re-ordering.
    * Trigger pattern change routes through
      ``triggers_to_replace``.
    * Empty existing manifest triggers a full provision.
"""

from __future__ import annotations

import random
import string
from typing import Any

from domain.incremental import (
    compute_config_hash,
    compute_resource_diff,
)
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.resource_manifest import (
    LambdaResourceEntry,
    ResourceManifest,
    TriggerResourceEntry,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_ID_ALPHABET = string.ascii_lowercase + string.digits + "-"
_instance_id = st.text(alphabet=_ID_ALPHABET, min_size=3, max_size=16)
_node_type = st.sampled_from(
    [
        "send-email",
        "image-generation",
        "image-metadata-extract",
        "image-dzi-tiles",
        "conditional-branch",
    ]
)
_non_trigger_category = st.sampled_from(
    [
        NodeCategory.MEDIA_PROCESSING,
        NodeCategory.DATA_TRANSFORMATION,
        NodeCategory.MEDIA_PROCESSING,
        NodeCategory.CONTENT_ANALYSIS,
    ]
)
_trigger_category = st.just(NodeCategory.TRIGGER)
_config_dict = st.dictionaries(
    keys=st.text(alphabet=string.ascii_letters, min_size=1, max_size=8),
    values=st.one_of(
        st.integers(min_value=-100, max_value=100),
        st.text(alphabet=string.ascii_letters, min_size=0, max_size=16),
        st.booleans(),
    ),
    min_size=0,
    max_size=5,
)


@st.composite
def _non_trigger_node(draw: st.DrawFn) -> NodeConfig:
    return NodeConfig(
        instance_id=draw(_instance_id),
        node_type=draw(_node_type),
        alias=draw(st.text(alphabet=string.ascii_letters, min_size=1, max_size=12)),
        category=draw(_non_trigger_category),
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=draw(_config_dict),
    )


@st.composite
def _trigger_node(draw: st.DrawFn) -> NodeConfig:
    return NodeConfig(
        instance_id=draw(_instance_id),
        node_type="manual-trigger",
        alias=draw(st.text(alphabet=string.ascii_letters, min_size=1, max_size=12)),
        category=NodeCategory.TRIGGER,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=draw(_config_dict),
    )


def _unique_nodes(nodes: list[NodeConfig]) -> list[NodeConfig]:
    """Deduplicate by ``instance_id`` AND by ``alias``, keeping the first.

    Alias uniqueness matters as much as instance_id uniqueness, because the
    generator builds its symbol tables keyed by alias —
    ``{n.alias: n.instance_id for n in nodes}`` — as does the ARN table
    ``compute_resource_diff`` hands it. Two nodes sharing an alias make both of
    those depend on list ORDER, which is precisely what the determinism property
    below asserts is impossible. It was generating a graph the platform never
    accepts and then holding the code to a promise it cannot keep for it: with a
    duplicate alias the shuffled diff legitimately differs, and the property
    failed intermittently depending on the Hypothesis seed.

    It is a real invariant, not a testing convenience: an alias is what
    ``{{nodes.<alias>.output.*}}`` resolves through, so a duplicate would make
    every cross-node reference to it ambiguous.
    """
    seen_ids: set[str] = set()
    seen_aliases: set[str] = set()
    out: list[NodeConfig] = []
    for node in nodes:
        if node.instance_id in seen_ids or node.alias in seen_aliases:
            continue
        seen_ids.add(node.instance_id)
        seen_aliases.add(node.alias)
        out.append(node)
    return out


_desired_nodes = st.lists(_non_trigger_node(), min_size=1, max_size=8).map(_unique_nodes)


# ---------------------------------------------------------------------------
# Fake callable fixtures (pure and deterministic)
# ---------------------------------------------------------------------------


def _artifact_resolver(node_type: str) -> tuple[str, str]:
    return (f"s3://bucket/{node_type}/handler.zip", f"sha_{node_type}")


def _env_builder(node: NodeConfig) -> dict[str, Any]:
    return {"NODE_INSTANCE_ID": node.instance_id, "NODE_TYPE": node.node_type}


def _sfn_hash(nodes: list[NodeConfig], edges: list[EdgeConfig], arns: dict[str, str]) -> str:
    # The ASL hash depends on the sorted instance IDs + sorted edges + ARNs.
    node_ids = sorted(n.instance_id for n in nodes)
    edge_tuples = sorted((e.source, e.source_handle, e.target, e.target_handle) for e in edges)
    arn_pairs = sorted(arns.items())
    return f"sfn_{hash((tuple(node_ids), tuple(edge_tuples), tuple(arn_pairs))) & 0xFFFFFFFF:x}"


def _trigger_pattern_hash(node: NodeConfig) -> str:
    return f"pat_{compute_config_hash(node.configuration)}"


def _build_manifest_matching(nodes: list[NodeConfig]) -> ResourceManifest:
    """Build a manifest whose entries exactly match the supplied nodes.

    After this call a diff against ``nodes`` produces ``has_changes == False``
    because every Lambda's artifact SHA and config hash are in sync.
    """
    manifest = ResourceManifest(
        iam_role_arn="arn:aws:iam::123:role/pipe",
        sfn_arn="arn:aws:states:us-east-1:123:stateMachine/pipe",
    )
    arns: dict[str, str] = {}
    for node in nodes:
        if node.category == NodeCategory.TRIGGER:
            manifest.triggers[node.instance_id] = TriggerResourceEntry(
                node_instance_id=node.instance_id,
                trigger_type="eventbridge",
                arn=f"arn:aws:events:us-east-1:123:rule/{node.instance_id}",
                pattern_hash=_trigger_pattern_hash(node),
            )
            continue
        _s3_uri, code_sha = _artifact_resolver(node.node_type)
        arn = f"arn:aws:lambda:us-east-1:123:function:fn-{node.instance_id}"
        # ALIAS-keyed, because that is the shape `provision_lambdas_parallel`
        # returns and the shape `sfn_generator.generate` looks ARNs up by. This
        # fixture previously keyed the symbol table by instance_id, matching the
        # bug in `compute_resource_diff` rather than the production contract —
        # so the no-op invariant held while a real redeploy hashed an ASL in
        # which no node had its own Lambda.
        arns[node.alias] = arn
        manifest.lambdas[node.instance_id] = LambdaResourceEntry(
            arn=arn,
            node_instance_id=node.instance_id,
            node_type=node.node_type,
            version="1.0.0",
            code_sha256=code_sha,
            config_hash=compute_config_hash(node.configuration),
        )
    # SFN hash must match the one the diff will compute for the unchanged
    # Lambdas — populate after arns are known.
    manifest.sfn_definition_hash = _sfn_hash(
        [n for n in nodes if n.category != NodeCategory.TRIGGER], [], arns
    )
    return manifest


# ---------------------------------------------------------------------------
# No-op redeploy
# ---------------------------------------------------------------------------


class TestNoOpRedeploy:
    """identical desired state has no changes."""

    @settings(max_examples=100, deadline=None)
    @given(nodes=_desired_nodes)
    def test_identical_state_has_no_changes(self, nodes: list[NodeConfig]) -> None:
        """"""
        manifest = _build_manifest_matching(nodes)
        diff = compute_resource_diff(
            manifest,
            nodes,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        assert diff.has_changes is False
        assert diff.sfn_needs_update is False
        assert diff.lambdas_to_create == []
        assert diff.lambdas_to_update_code == {}
        assert diff.lambdas_to_update_config == {}
        assert diff.lambdas_to_delete == {}
        assert set(diff.lambdas_unchanged) == {n.instance_id for n in nodes}


# ---------------------------------------------------------------------------
# Existing-partition equality
# ---------------------------------------------------------------------------


class TestExistingPartition:
    """every existing Lambda goes into exactly one bucket."""

    @settings(max_examples=100, deadline=None)
    @given(nodes=_desired_nodes)
    def test_existing_ids_covered_exactly_once(self, nodes: list[NodeConfig]) -> None:
        """

        Every existing Lambda instance ID appears in exactly one of
        ``unchanged``, ``to_update_code``, ``to_update_config``, or
        ``to_delete``. (``to_update_code`` and ``to_update_config`` may
        overlap by design, so we check set-union.)
        """
        manifest = _build_manifest_matching(nodes)
        # Drop a handful of nodes so they become deletes.
        reduced = nodes[: max(1, len(nodes) // 2)]
        diff = compute_resource_diff(
            manifest,
            reduced,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )

        existing_ids = set(manifest.lambdas.keys())
        covered = (
            set(diff.lambdas_unchanged)
            | set(diff.lambdas_to_update_code)
            | set(diff.lambdas_to_update_config)
            | set(diff.lambdas_to_delete)
        )
        assert covered == existing_ids


# ---------------------------------------------------------------------------
# Desired-partition equality
# ---------------------------------------------------------------------------


class TestDesiredPartition:
    """every desired non-trigger node goes into exactly one bucket."""

    @settings(max_examples=100, deadline=None)
    @given(nodes=_desired_nodes)
    def test_desired_ids_covered_exactly_once(self, nodes: list[NodeConfig]) -> None:
        """"""
        manifest = _build_manifest_matching(nodes)
        diff = compute_resource_diff(
            manifest,
            nodes,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        desired_ids = {n.instance_id for n in nodes if n.category != NodeCategory.TRIGGER}
        covered = (
            {n.instance_id for n in diff.lambdas_to_create}
            | set(diff.lambdas_unchanged)
            | set(diff.lambdas_to_update_code)
            | set(diff.lambdas_to_update_config)
        )
        assert covered == desired_ids


# ---------------------------------------------------------------------------
# Single-config change
# ---------------------------------------------------------------------------


class TestSingleConfigChange:
    """exactly one node's config change yields exactly one update."""

    @settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.filter_too_much])
    @given(nodes=_desired_nodes.filter(lambda xs: len(xs) >= 2))
    def test_one_config_change_produces_single_update(self, nodes: list[NodeConfig]) -> None:
        """"""
        manifest = _build_manifest_matching(nodes)
        # Mutate exactly one node's config so its config_hash differs.
        target = nodes[0]
        nodes = [
            NodeConfig(
                instance_id=target.instance_id,
                node_type=target.node_type,
                alias=target.alias,
                category=target.category,
                execution_pattern=target.execution_pattern,
                position=target.position,
                # A parameter, not a `__` bookkeeping key: those are not hashed.
                configuration={"changed": target.instance_id},
                retry_policy=target.retry_policy,
                version=target.version,
            ),
            *nodes[1:],
        ]

        diff = compute_resource_diff(
            manifest,
            nodes,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )

        assert list(diff.lambdas_to_update_config) == [target.instance_id]
        assert diff.lambdas_to_update_code == {}
        assert diff.lambdas_to_create == []
        assert diff.lambdas_to_delete == {}


# ---------------------------------------------------------------------------
# Determinism under shuffling
# ---------------------------------------------------------------------------


class TestDeterminism:
    """shuffled inputs produce equal outputs."""

    @settings(max_examples=100, deadline=None)
    @given(nodes=_desired_nodes, seed=st.integers(min_value=0, max_value=10_000))
    def test_shuffled_inputs_produce_identical_diff(
        self, nodes: list[NodeConfig], seed: int
    ) -> None:
        """

        Re-ordering the node list must not change the computed diff's
        key membership — outputs are a pure function of input content,
        not input order.
        """
        manifest = _build_manifest_matching(nodes)
        rng = random.Random(seed)
        shuffled = nodes[:]
        rng.shuffle(shuffled)

        diff_a = compute_resource_diff(
            manifest,
            nodes,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        diff_b = compute_resource_diff(
            manifest,
            shuffled,
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )

        assert {n.instance_id for n in diff_a.lambdas_to_create} == {
            n.instance_id for n in diff_b.lambdas_to_create
        }
        assert diff_a.lambdas_unchanged == diff_b.lambdas_unchanged
        assert diff_a.lambdas_to_update_code == diff_b.lambdas_to_update_code
        assert diff_a.lambdas_to_update_config == diff_b.lambdas_to_update_config
        assert diff_a.lambdas_to_delete == diff_b.lambdas_to_delete
        assert diff_a.has_changes == diff_b.has_changes
        assert diff_a.sfn_needs_update == diff_b.sfn_needs_update


# ---------------------------------------------------------------------------
# trigger pattern change goes to replace
# ---------------------------------------------------------------------------


class TestTriggerReplace:
    """trigger whose pattern changed appears in ``triggers_to_replace``."""

    def test_pattern_change_triggers_replace(self) -> None:
        trigger = NodeConfig(
            instance_id="t-1",
            node_type="manual-trigger",
            alias="manual",
            category=NodeCategory.TRIGGER,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={"cron": "0 0 * * *"},
        )
        action = NodeConfig(
            instance_id="i-1",
            node_type="send-email",
            alias="email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        manifest = _build_manifest_matching([trigger, action])
        # Mutate the trigger config so its pattern hash changes.
        changed_trigger = NodeConfig(
            instance_id=trigger.instance_id,
            node_type=trigger.node_type,
            alias=trigger.alias,
            category=trigger.category,
            execution_pattern=trigger.execution_pattern,
            configuration={"cron": "0 12 * * *"},
        )
        diff = compute_resource_diff(
            manifest,
            [changed_trigger, action],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        assert [n.instance_id for n in diff.triggers_to_replace] == [trigger.instance_id]
        assert diff.triggers_to_create == []
        assert diff.triggers_to_delete == {}


# ---------------------------------------------------------------------------
# no existing manifest => full provision
# ---------------------------------------------------------------------------


class TestFullProvision:
    """cold start classifies as a full provision."""

    def test_none_manifest_full_provision(self) -> None:
        node = NodeConfig(
            instance_id="i-1",
            node_type="send-email",
            alias="email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        diff = compute_resource_diff(
            None,
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        assert diff.is_full_provision is True
        assert diff.has_changes is True
        assert [n.instance_id for n in diff.lambdas_to_create] == [node.instance_id]
        assert diff.sfn_needs_update is True

    def test_empty_manifest_full_provision(self) -> None:
        node = NodeConfig(
            instance_id="i-1",
            node_type="send-email",
            alias="email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        diff = compute_resource_diff(
            ResourceManifest(),
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        assert diff.is_full_provision is True
        assert diff.has_changes is True


# ---------------------------------------------------------------------------
# Layer drift — a platform layer bump forces a full node reconcile
# ---------------------------------------------------------------------------


class TestLayerDrift:
    """A node-middleware / platform layer bump must reach live nodes.

    The manifest tracks ``layers_hash``; when the resolved layer ARNs change
    (e.g. a node-middleware SDK republish) the node routes to
    ``lambdas_to_update_code`` — the only bucket that does a full reconcile
    including layers — even though code and config are byte-identical.
    """

    def _node(self) -> NodeConfig:
        return NodeConfig(
            instance_id="i-1",
            node_type="send-email",
            alias="email",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={"k": "v"},
        )

    def _manifest_with_layers(self, node: NodeConfig, layers_hash: str) -> ResourceManifest:
        manifest = ResourceManifest(
            iam_role_arn="arn:aws:iam::123:role/pipe",
            sfn_arn="arn:aws:states:us-east-1:123:stateMachine/pipe",
        )
        _s3_uri, code_sha = _artifact_resolver(node.node_type)
        arn = f"arn:aws:lambda:us-east-1:123:function:fn-{node.instance_id}"
        manifest.lambdas[node.instance_id] = LambdaResourceEntry(
            arn=arn,
            node_instance_id=node.instance_id,
            node_type=node.node_type,
            version="1.0.0",
            code_sha256=code_sha,
            config_hash=compute_config_hash(node.configuration),
            layers_hash=layers_hash,
        )
        manifest.sfn_definition_hash = _sfn_hash([node], [], {node.alias: arn})
        return manifest

    def test_layer_bump_forces_update_code(self) -> None:
        from domain.incremental import compute_layers_hash  # noqa: PLC0415

        node = self._node()
        # Manifest recorded layer v17; the resolver now returns v21.
        manifest = self._manifest_with_layers(node, compute_layers_hash(["layer:v17"]))
        diff = compute_resource_diff(
            manifest,
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
            layers_resolver=lambda _n: ["layer:v21"],
        )
        assert node.instance_id in diff.lambdas_to_update_code
        assert node.instance_id not in diff.lambdas_unchanged
        assert diff.has_changes is True

    def test_same_layers_stays_unchanged(self) -> None:
        from domain.incremental import compute_layers_hash  # noqa: PLC0415

        node = self._node()
        manifest = self._manifest_with_layers(node, compute_layers_hash(["layer:v21"]))
        diff = compute_resource_diff(
            manifest,
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
            layers_resolver=lambda _n: ["layer:v21"],
        )
        assert node.instance_id in diff.lambdas_unchanged
        assert diff.lambdas_to_update_code == {}

    def test_legacy_empty_layers_hash_reconciles_once(self) -> None:
        node = self._node()
        # Pre-field manifest: layers_hash defaults to "" → treat as unknown,
        # reconcile once so the current layers get recorded.
        manifest = self._manifest_with_layers(node, "")
        diff = compute_resource_diff(
            manifest,
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
            layers_resolver=lambda _n: ["layer:v21"],
        )
        assert node.instance_id in diff.lambdas_to_update_code

    def test_no_resolver_ignores_layers(self) -> None:
        """Back-compat: without a resolver, layer state is never consulted."""
        node = self._node()
        manifest = self._manifest_with_layers(node, "")
        diff = compute_resource_diff(
            manifest,
            [node],
            [],
            artifact_resolver=_artifact_resolver,
            env_builder=_env_builder,
            sfn_hash=_sfn_hash,
            trigger_pattern_hash=_trigger_pattern_hash,
        )
        assert node.instance_id in diff.lambdas_unchanged
