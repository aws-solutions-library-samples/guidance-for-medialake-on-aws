"""Unit tests for SfnDefinitionGenerator._build_handle_adjacency (CB-2).

Validates the new handle-aware adjacency map that is additive on top of the
existing ``_build_adjacency`` method. These tests call the method directly
(not via ``generate()``) to keep them isolated from the full compile path.

See: backend/src/pipelines/infra/sfn_generator.py :: _build_handle_adjacency
"""

from __future__ import annotations

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
)
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        retry_policy=None,
        configuration={},
    )


def _edge(
    source: str,
    target: str,
    source_handle: str = "out",
    target_handle: str = "in",
    data_type: str = "any",
) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{source_handle}->{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
        data_type=data_type,
    )


def _edge_no_handle(source: str, target: str) -> EdgeConfig:
    """Edge with an empty source_handle — represents the linear path."""
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle="",
        target=target,
        target_handle="in",
        data_type="any",
    )


# ---------------------------------------------------------------------------
# Tests: handle-aware adjacency
# ---------------------------------------------------------------------------


class TestBuildHandleAdjacency:
    """Unit tests for _build_handle_adjacency."""

    def test_two_handles_map_to_correct_targets(self) -> None:
        """Branch node with 'true' and 'false' handles maps each to the right state."""
        branch = _node("n_branch", "cond")
        target_a = _node("n_a", "state_a")
        target_b = _node("n_b", "state_b")

        sorted_nodes = [branch, target_a, target_b]
        state_names = {"n_branch": "cond", "n_a": "state_a", "n_b": "state_b"}

        edges = [
            _edge("n_branch", "n_a", source_handle="true"),
            _edge("n_branch", "n_b", source_handle="false"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        assert "n_branch" in result
        assert result["n_branch"]["true"] == "state_a"
        assert result["n_branch"]["false"] == "state_b"

    def test_linear_edges_with_default_handle_excluded(self) -> None:
        """Edges where source_handle is non-empty but belongs to linear wiring
        are correctly captured, while empty handles are excluded."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")

        sorted_nodes = [a, b]
        state_names = {"n_a": "step_a", "n_b": "step_b"}

        # Edge with no handle at all (empty string) → excluded
        edges = [_edge_no_handle("n_a", "n_b")]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        # Empty source_handle → not included in handle adjacency
        assert result == {}

    def test_non_empty_handle_edge_included(self) -> None:
        """Even a single non-empty handle edge on a linear node is captured."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")

        sorted_nodes = [a, b]
        state_names = {"n_a": "step_a", "n_b": "step_b"}

        edges = [_edge("n_a", "n_b", source_handle="out")]  # "out" is non-empty

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        assert "n_a" in result
        assert result["n_a"]["out"] == "step_b"

    def test_nodes_without_handle_edges_absent_from_result(self) -> None:
        """Nodes that have no handle-bearing outgoing edges are absent."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")
        c = _node("n_c", "step_c")

        # Only a→b has a handle; b→c has none
        sorted_nodes = [a, b, c]
        state_names = {"n_a": "step_a", "n_b": "step_b", "n_c": "step_c"}
        edges = [
            _edge("n_a", "n_b", source_handle="primary"),
            _edge_no_handle("n_b", "n_c"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        assert "n_a" in result
        assert "n_b" not in result
        assert "n_c" not in result

    def test_trigger_node_edges_silently_ignored(self) -> None:
        """Edges whose source is a trigger (not in sorted_nodes) are ignored."""
        # "n_trig" is a trigger node id deliberately NOT in sorted_nodes.
        action = _node("n_a", "step_a")

        sorted_nodes = [action]
        state_names = {"n_a": "step_a"}

        # Edge from the trigger node (not in sorted_nodes)
        edges = [_edge("n_trig", "n_a", source_handle="fire")]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        # Trigger's edge should be silently ignored since "n_trig" is not in node_ids
        assert result == {}

    def test_duplicate_handle_deduped_by_topo_order(self) -> None:
        """When two edges share the same (source, handle), lowest topo-order target wins."""
        branch = _node("n_branch", "cond")
        first = _node("n_first", "first_state")
        second = _node("n_second", "second_state")

        # first appears before second in topo order
        sorted_nodes = [branch, first, second]
        state_names = {
            "n_branch": "cond",
            "n_first": "first_state",
            "n_second": "second_state",
        }

        # Two edges with the same handle pointing to different targets
        edges = [
            _edge("n_branch", "n_second", source_handle="out"),  # topo index 2
            _edge("n_branch", "n_first", source_handle="out"),  # topo index 1
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        # Should pick first (lower topo index)
        assert result["n_branch"]["out"] == "first_state"

    def test_multiple_source_nodes_each_get_own_map(self) -> None:
        """Multiple nodes can each have their own handle → target entries."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")
        c = _node("n_c", "step_c")
        d = _node("n_d", "step_d")

        sorted_nodes = [a, b, c, d]
        state_names = {
            "n_a": "step_a",
            "n_b": "step_b",
            "n_c": "step_c",
            "n_d": "step_d",
        }

        edges = [
            _edge("n_a", "n_b", source_handle="left"),
            _edge("n_a", "n_c", source_handle="right"),
            _edge("n_b", "n_d", source_handle="done"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        assert result["n_a"] == {"left": "step_b", "right": "step_c"}
        assert result["n_b"] == {"done": "step_d"}
        assert "n_c" not in result
        assert "n_d" not in result

    def test_handle_maps_are_sorted_by_handle_name(self) -> None:
        """Inner dicts are sorted by handle name for deterministic ordering."""
        branch = _node("n_b", "branch")
        x = _node("n_x", "x_state")
        y = _node("n_y", "y_state")
        z = _node("n_z", "z_state")

        sorted_nodes = [branch, x, y, z]
        state_names = {
            "n_b": "branch",
            "n_x": "x_state",
            "n_y": "y_state",
            "n_z": "z_state",
        }

        edges = [
            _edge("n_b", "n_z", source_handle="z_handle"),
            _edge("n_b", "n_x", source_handle="a_handle"),
            _edge("n_b", "n_y", source_handle="m_handle"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        keys = list(result["n_b"].keys())
        assert keys == sorted(keys), "Handle keys should be in sorted order"

    def test_empty_pipeline_returns_empty_dict(self) -> None:
        """No edges → empty result dict."""
        a = _node("n_a", "solo")

        gen = SfnDefinitionGenerator()
        result = gen._build_handle_adjacency([a], [], {"n_a": "solo"})

        assert result == {}

    def test_does_not_modify_existing_adjacency_output(self) -> None:
        """Calling _build_handle_adjacency does not affect _build_adjacency output."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")

        sorted_nodes = [a, b]
        state_names = {"n_a": "step_a", "n_b": "step_b"}
        edges = [_edge("n_a", "n_b", source_handle="out")]

        gen = SfnDefinitionGenerator()

        # Call _build_adjacency first, record result
        linear_adj = gen._build_adjacency(sorted_nodes, edges, state_names)

        # Now call the new method
        handle_adj = gen._build_handle_adjacency(sorted_nodes, edges, state_names)

        # linear adjacency must be unchanged
        assert linear_adj == {"n_a": "step_b"}
        # handle adjacency is populated separately
        assert handle_adj == {"n_a": {"out": "step_b"}}


# ---------------------------------------------------------------------------
# Tests: _build_adjacency is UNCHANGED (regression guard)
# ---------------------------------------------------------------------------


class TestBuildAdjacencyUnchanged:
    """Regression guard: _build_adjacency signature and output are identical
    to pre-CB-2 behavior (no modification was made)."""

    def test_linear_chain_adjacency(self) -> None:
        """_build_adjacency still produces correct Next references for a linear chain."""
        a = _node("n_001", "step_a")
        b = _node("n_002", "step_b")
        c = _node("n_003", "step_c")

        sorted_nodes = [a, b, c]
        state_names = {"n_001": "step_a", "n_002": "step_b", "n_003": "step_c"}
        edges = [
            _edge("n_001", "n_002"),
            _edge("n_002", "n_003"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_adjacency(sorted_nodes, edges, state_names)

        assert result == {"n_001": "step_b", "n_002": "step_c"}
        assert "n_003" not in result  # last node has no next

    def test_diamond_dag_adjacency_picks_first_topo_successor(self) -> None:
        """_build_adjacency picks the first topological successor in a diamond."""
        a = _node("n_a", "ingest")
        b = _node("n_b", "path_b")
        c = _node("n_c", "path_c")
        d = _node("n_d", "aggregate")

        sorted_nodes = [a, b, c, d]
        state_names = {"n_a": "ingest", "n_b": "path_b", "n_c": "path_c", "n_d": "aggregate"}
        edges = [
            _edge("n_a", "n_b"),
            _edge("n_a", "n_c"),
            _edge("n_b", "n_d"),
            _edge("n_c", "n_d"),
        ]

        gen = SfnDefinitionGenerator()
        result = gen._build_adjacency(sorted_nodes, edges, state_names)

        # n_a → first topo successor is n_b
        assert result["n_a"] == "path_b"
        # n_b and n_c both point to n_d
        assert result["n_b"] == "aggregate"
        assert result["n_c"] == "aggregate"
