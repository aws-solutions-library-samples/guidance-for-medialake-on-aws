"""Property tests for :func:`domain.testing.extract_graph_subset`.

Covers:
    * ``start_from`` is always
      present in the extracted subset.
    * Every edge in the subset has
      both endpoints inside the subset.
    * When ``stop_at`` is provided,
      no node reachable *only* by transiting past ``stop_at`` appears
      in the subset.
"""

from __future__ import annotations

import string

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
    PipelineSettings,
)
from domain.testing import SubsetExtractionError, extract_graph_subset
from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_node_alphabet = string.ascii_lowercase + string.digits
_instance_id = st.text(alphabet=_node_alphabet + "-", min_size=3, max_size=10)


def _unique_instance_ids(nodes: list[NodeConfig]) -> list[NodeConfig]:
    """Deduplicate generated nodes by instance_id, preserving order."""
    seen: set[str] = set()
    out: list[NodeConfig] = []
    for node in nodes:
        if node.instance_id in seen:
            continue
        seen.add(node.instance_id)
        out.append(node)
    return out


@st.composite
def _acyclic_pipeline(draw: st.DrawFn) -> PipelineConfiguration:
    """Generate a random DAG with 2-10 nodes and up to 2*N edges.

    We enforce acyclicity by numbering the nodes in their generation
    order and only producing edges ``i -> j`` with ``i < j``. This is
    cheap and mirrors the real pipeline constraint that connections go
    forward in topological order.
    """
    ids = draw(
        st.lists(_instance_id, min_size=2, max_size=10, unique=True),
    )
    nodes = [
        NodeConfig(
            instance_id=node_id,
            node_type="test-node",
            alias=f"a_{node_id}",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        )
        for node_id in ids
    ]

    n = len(ids)
    # Generate at most 2n candidate forward edges; each candidate is
    # drawn independently so the resulting edge set may be sparse.
    max_edges = min(2 * n, n * (n - 1) // 2 or 1)
    edge_count = draw(st.integers(min_value=0, max_value=max_edges))
    edges: list[EdgeConfig] = []
    for _ in range(edge_count):
        i = draw(st.integers(min_value=0, max_value=n - 2))
        j = draw(st.integers(min_value=i + 1, max_value=n - 1))
        edges.append(
            EdgeConfig(
                id=f"{ids[i]}-{ids[j]}-{len(edges)}",
                source=ids[i],
                source_handle="out",
                target=ids[j],
                target_handle="in",
                data_type="any",
            ),
        )

    return PipelineConfiguration(
        nodes=_unique_instance_ids(nodes),
        edges=edges,
        settings=PipelineSettings(),
    )


# ---------------------------------------------------------------------------
# start_from is always present
# ---------------------------------------------------------------------------


class TestStartFromAlwaysIncluded:
    """``start_from`` is always present in the subset."""

    @settings(max_examples=100, deadline=None)
    @given(config=_acyclic_pipeline(), seed=st.integers(min_value=0, max_value=100))
    def test_start_from_present_without_stop(
        self, config: PipelineConfiguration, seed: int
    ) -> None:
        """"""
        start_from = config.nodes[seed % len(config.nodes)].instance_id
        subset = extract_graph_subset(config, start_from)
        assert any(n.instance_id == start_from for n in subset.nodes)

    @settings(max_examples=100, deadline=None)
    @given(
        config=_acyclic_pipeline(),
        start_seed=st.integers(min_value=0, max_value=100),
        stop_seed=st.integers(min_value=0, max_value=100),
    )
    def test_start_from_present_with_stop(
        self,
        config: PipelineConfiguration,
        start_seed: int,
        stop_seed: int,
    ) -> None:
        start_from = config.nodes[start_seed % len(config.nodes)].instance_id
        stop_at = config.nodes[stop_seed % len(config.nodes)].instance_id
        subset = extract_graph_subset(config, start_from, stop_at)
        assert any(n.instance_id == start_from for n in subset.nodes)


# ---------------------------------------------------------------------------
# Every edge has both endpoints in the subset
# ---------------------------------------------------------------------------


class TestEdgeEndpointsInSubset:
    """every subset edge has both endpoints in the subset."""

    @settings(max_examples=100, deadline=None)
    @given(config=_acyclic_pipeline(), seed=st.integers(min_value=0, max_value=100))
    def test_every_edge_has_both_endpoints(self, config: PipelineConfiguration, seed: int) -> None:
        """"""
        start_from = config.nodes[seed % len(config.nodes)].instance_id
        subset = extract_graph_subset(config, start_from)
        subset_ids = {n.instance_id for n in subset.nodes}
        for edge in subset.edges:
            assert edge.source in subset_ids
            assert edge.target in subset_ids

    @settings(max_examples=100, deadline=None)
    @given(
        config=_acyclic_pipeline(),
        start_seed=st.integers(min_value=0, max_value=100),
        stop_seed=st.integers(min_value=0, max_value=100),
    )
    def test_every_edge_has_both_endpoints_with_stop(
        self,
        config: PipelineConfiguration,
        start_seed: int,
        stop_seed: int,
    ) -> None:
        start_from = config.nodes[start_seed % len(config.nodes)].instance_id
        stop_at = config.nodes[stop_seed % len(config.nodes)].instance_id
        subset = extract_graph_subset(config, start_from, stop_at)
        subset_ids = {n.instance_id for n in subset.nodes}
        for edge in subset.edges:
            assert edge.source in subset_ids
            assert edge.target in subset_ids


# ---------------------------------------------------------------------------
# stop_at terminates traversal
# ---------------------------------------------------------------------------


class TestStopAtTerminatesTraversal:
    """no node downstream-only of ``stop_at`` appears in the subset."""

    @settings(max_examples=100, deadline=None)
    @given(
        config=_acyclic_pipeline(),
        start_seed=st.integers(min_value=0, max_value=100),
        stop_seed=st.integers(min_value=0, max_value=100),
    )
    def test_nodes_reachable_only_past_stop_at_are_excluded(
        self,
        config: PipelineConfiguration,
        start_seed: int,
        stop_seed: int,
    ) -> None:
        """

        For every node ``n`` in the subset, ``n`` is reachable from
        ``start_from`` via a path that does NOT transit through any
        ``stop_at``-successor (i.e. every predecessor edge on some
        reachable path is either ``start_from -> n`` or lives entirely
        within the pre-``stop_at`` slice).
        """
        start_from = config.nodes[start_seed % len(config.nodes)].instance_id
        stop_at = config.nodes[stop_seed % len(config.nodes)].instance_id

        subset = extract_graph_subset(config, start_from, stop_at)
        subset_ids = {n.instance_id for n in subset.nodes}

        # Reference computation: forward-reachable set from start_from
        # with ``stop_at``'s outgoing edges pruned.
        adjacency: dict[str, list[str]] = {n.instance_id: [] for n in config.nodes}
        for edge in config.edges:
            if edge.source in adjacency:
                adjacency[edge.source].append(edge.target)

        reachable: set[str] = set()
        stack = [start_from]
        while stack:
            current = stack.pop()
            if current in reachable:
                continue
            reachable.add(current)
            if current == stop_at:
                # Do not follow stop_at's outgoing edges.
                continue
            for neighbor in adjacency.get(current, []):
                if neighbor not in reachable:
                    stack.append(neighbor)

        assert subset_ids == reachable


# ---------------------------------------------------------------------------
# Concrete regression examples
# ---------------------------------------------------------------------------


def _n(instance_id: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=f"a_{instance_id}",
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _e(source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


class TestExplicitRegressionCases:
    """Concrete examples to catch obvious regressions quickly in CI."""

    def test_linear_chain_from_middle(self) -> None:
        """A→B→C→D: start_from=B → subset is [B, C, D] with edges B→C, C→D."""
        config = PipelineConfiguration(
            nodes=[_n("a"), _n("b"), _n("c"), _n("d")],
            edges=[_e("a", "b"), _e("b", "c"), _e("c", "d")],
            settings=PipelineSettings(),
        )
        subset = extract_graph_subset(config, "b")
        assert {n.instance_id for n in subset.nodes} == {"b", "c", "d"}
        assert {(e.source, e.target) for e in subset.edges} == {("b", "c"), ("c", "d")}

    def test_linear_chain_with_stop_at(self) -> None:
        """A→B→C→D with start=A, stop=C: subset is [A, B, C]; D excluded."""
        config = PipelineConfiguration(
            nodes=[_n("a"), _n("b"), _n("c"), _n("d")],
            edges=[_e("a", "b"), _e("b", "c"), _e("c", "d")],
            settings=PipelineSettings(),
        )
        subset = extract_graph_subset(config, "a", "c")
        assert {n.instance_id for n in subset.nodes} == {"a", "b", "c"}
        # Edge C→D is pruned because D is not in the subset.
        assert {(e.source, e.target) for e in subset.edges} == {("a", "b"), ("b", "c")}

    def test_diamond_from_top(self) -> None:
        """A→B, A→C, B→D, C→D: start_from=A returns all four nodes."""
        config = PipelineConfiguration(
            nodes=[_n("a"), _n("b"), _n("c"), _n("d")],
            edges=[_e("a", "b"), _e("a", "c"), _e("b", "d"), _e("c", "d")],
            settings=PipelineSettings(),
        )
        subset = extract_graph_subset(config, "a")
        assert {n.instance_id for n in subset.nodes} == {"a", "b", "c", "d"}

    def test_disconnected_subgraph_excluded(self) -> None:
        """A→B, C→D (disjoint): start_from=A returns only [A, B]."""
        config = PipelineConfiguration(
            nodes=[_n("a"), _n("b"), _n("c"), _n("d")],
            edges=[_e("a", "b"), _e("c", "d")],
            settings=PipelineSettings(),
        )
        subset = extract_graph_subset(config, "a")
        assert {n.instance_id for n in subset.nodes} == {"a", "b"}

    def test_unknown_start_from_raises(self) -> None:
        config = PipelineConfiguration(
            nodes=[_n("a")],
            edges=[],
            settings=PipelineSettings(),
        )
        with pytest.raises(SubsetExtractionError):
            extract_graph_subset(config, "does-not-exist")

    def test_unknown_stop_at_raises(self) -> None:
        config = PipelineConfiguration(
            nodes=[_n("a")],
            edges=[],
            settings=PipelineSettings(),
        )
        with pytest.raises(SubsetExtractionError):
            extract_graph_subset(config, "a", stop_at="missing")
