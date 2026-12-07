"""Unit + property tests for the templates dependency-graph domain module.

 (typed edges), 3.5 (acyclic check + topological sort
over depends_on/references; composes/compatible_with/triggers do not affect order;
cycles raise TEMPLATE-006).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.dependency_graph import (
    Edge,
    find_cycle,
    topological_levels,
    topological_order,
)
from templates.domain.errors import CircularDependencyError, InvalidManifestError


class TestTopologicalOrder:
    def test_example_package_dict_edges(self) -> None:
        node_ids = [
            "schema.review.output",
            "prompt.review.system",
            "pipeline.review.main",
        ]
        edges = [
            {"from": "prompt.review.system", "to": "schema.review.output", "type": "references"},
            {"from": "pipeline.review.main", "to": "prompt.review.system", "type": "references"},
            {"from": "pipeline.review.main", "to": "schema.review.output", "type": "references"},
        ]
        assert topological_order(node_ids, edges) == [
            "schema.review.output",
            "prompt.review.system",
            "pipeline.review.main",
        ]

    def test_no_edges_is_lexicographic(self) -> None:
        assert topological_order(["c", "a", "b"], []) == ["a", "b", "c"]

    def test_non_ordering_edges_do_not_constrain(self) -> None:
        edges = [
            Edge("a", "b", "composes"),
            Edge("a", "c", "triggers"),
            Edge("b", "c", "compatible_with"),
        ]
        # No ordering constraints → deterministic lexicographic order.
        assert topological_order(["a", "b", "c"], edges) == ["a", "b", "c"]

    def test_ordering_edges_constrain_non_ordering_ignored(self) -> None:
        edges = [
            Edge("pipeline", "prompt", "references"),
            Edge("pipeline", "schema", "references"),
            Edge("prompt", "schema", "references"),
            Edge("pipeline", "prompt", "composes"),  # ignored for ordering
        ]
        assert topological_order(["schema", "prompt", "pipeline"], edges) == [
            "schema",
            "prompt",
            "pipeline",
        ]

    def test_edge_endpoints_added_to_node_set(self) -> None:
        order = topological_order([], [Edge("pipeline", "schema", "references")])
        assert set(order) == {"pipeline", "schema"}
        assert order.index("schema") < order.index("pipeline")

    def test_tuple_edges_supported(self) -> None:
        assert topological_order(["a", "b"], [("b", "a", "depends_on")]) == ["a", "b"]


class TestCycles:
    def test_two_node_cycle_raises_template_006(self) -> None:
        with pytest.raises(CircularDependencyError) as exc:
            topological_order(["a", "b"], [Edge("a", "b"), Edge("b", "a")])
        assert exc.value.error_code == "TEMPLATE-006"
        assert exc.value.status_code == 422

    def test_three_node_cycle_raises(self) -> None:
        with pytest.raises(CircularDependencyError):
            topological_order(["a", "b", "c"], [Edge("a", "b"), Edge("b", "c"), Edge("c", "a")])

    def test_self_loop_raises(self) -> None:
        with pytest.raises(CircularDependencyError):
            topological_order(["a"], [Edge("a", "a", "references")])

    def test_find_cycle_empty_for_acyclic(self) -> None:
        assert find_cycle(["a", "b"], [Edge("a", "b", "references")]) == []

    def test_find_cycle_returns_closed_path(self) -> None:
        cycle = find_cycle(["a", "b"], [Edge("a", "b"), Edge("b", "a")])
        assert cycle
        assert cycle[0] == cycle[-1]


class TestInvalidEdges:
    def test_unknown_edge_type_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            topological_order(["a", "b"], [Edge("a", "b", "bogus")])

    def test_malformed_edge_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            topological_order(["a"], ["not-an-edge"])

    def test_dict_edge_missing_key_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            topological_order(["a", "b"], [{"from": "a", "type": "references"}])


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------


@st.composite
def _acyclic_graph(draw: st.DrawFn) -> tuple[list[str], list[Edge]]:
    """Generate an acyclic graph: edges only point from a later node to an
    earlier node in a random reference permutation, guaranteeing no cycle."""
    n = draw(st.integers(min_value=1, max_value=8))
    nodes = [f"n{i}" for i in range(n)]
    perm = draw(st.permutations(nodes))
    edges: list[Edge] = []
    candidate_pairs = [
        (perm[j], perm[i]) for i in range(n) for j in range(i + 1, n)
    ]  # (from=later, to=earlier) → to precedes from
    if candidate_pairs:
        chosen = draw(
            st.lists(
                st.sampled_from(candidate_pairs),
                max_size=min(len(candidate_pairs), 12),
                unique=True,
            )
        )
        for from_id, to_id in chosen:
            edge_type = draw(st.sampled_from(sorted(["depends_on", "references"])))
            edges.append(Edge(from_id, to_id, edge_type))
    return nodes, edges


class TestProperties:
    @settings(max_examples=200)
    @given(_acyclic_graph())
    def test_order_respects_every_ordering_edge(self, case: tuple[list[str], list[Edge]]) -> None:
        nodes, edges = case
        order = topological_order(nodes, edges)
        assert set(order) == set(nodes)
        assert len(order) == len(set(order))  # no duplicates
        position = {node: idx for idx, node in enumerate(order)}
        for edge in edges:
            assert position[edge.to_id] < position[edge.from_id]

    @settings(max_examples=200)
    @given(_acyclic_graph())
    def test_deterministic_regardless_of_input_order(
        self, case: tuple[list[str], list[Edge]]
    ) -> None:
        nodes, edges = case
        first = topological_order(nodes, edges)
        second = topological_order(list(reversed(nodes)), list(reversed(edges)))
        assert first == second


class TestTopologicalLevels:
    """The execution shape: levels run sequentially, a level runs in parallel."""

    def test_independent_nodes_collapse_into_one_level(self) -> None:
        assert topological_levels(["b", "a", "c"], []) == [["a", "b", "c"]]

    def test_a_chain_produces_one_node_per_level(self) -> None:
        edges = [Edge("c", "b"), Edge("b", "a")]
        assert topological_levels(["a", "b", "c"], edges) == [["a"], ["b"], ["c"]]

    def test_a_diamond_puts_the_two_middles_in_one_level(self) -> None:
        # top depends on left and right; both depend on base. The two middles are
        # independent of each other, so they must be creatable in parallel —
        # serializing them would double the depth of every fan-out package.
        edges = [
            Edge("top", "left"),
            Edge("top", "right"),
            Edge("left", "base"),
            Edge("right", "base"),
        ]
        assert topological_levels(["base", "left", "right", "top"], edges) == [
            ["base"],
            ["left", "right"],
            ["top"],
        ]

    def test_a_node_sits_in_the_earliest_level_its_prerequisites_permit(self) -> None:
        # `loner` has no prerequisites, so it belongs in level 0 even though the
        # chain beside it is three deep. Placing it later would make the level
        # count an artefact of iteration order rather than the graph's real depth.
        edges = [Edge("c", "b"), Edge("b", "a")]
        levels = topological_levels(["a", "b", "c", "loner"], edges)
        assert levels[0] == ["a", "loner"]

    def test_non_ordering_edges_do_not_deepen_the_levels(self) -> None:
        edges = [Edge("a", "b", "composes"), Edge("a", "b", "triggers")]
        assert topological_levels(["a", "b"], edges) == [["a", "b"]]

    def test_a_cycle_raises_with_the_cycle_named(self) -> None:
        with pytest.raises(CircularDependencyError) as exc:
            topological_levels(["a", "b"], [Edge("a", "b"), Edge("b", "a")])
        assert "->" in str(exc.value)

    def test_a_self_loop_raises(self) -> None:
        with pytest.raises(CircularDependencyError):
            topological_levels(["a"], [Edge("a", "a")])

    def test_a_malformed_edge_raises(self) -> None:
        with pytest.raises(InvalidManifestError):
            topological_levels(["a"], [{"from": "a"}])

    def test_edge_endpoints_absent_from_the_node_list_still_appear(self) -> None:
        levels = topological_levels([], [Edge("b", "a")])
        assert levels == [["a"], ["b"]]

    def test_empty_input_is_no_levels_rather_than_one_empty_level(self) -> None:
        assert topological_levels([], []) == []

    @settings(max_examples=200)
    @given(_acyclic_graph())
    def test_flattening_the_levels_is_a_valid_topological_order(
        self, case: tuple[list[str], list[Edge]]
    ) -> None:
        # The two functions must agree, because the plan persists levels while
        # anything reasoning about order reads the flattening.
        nodes, edges = case
        levels = topological_levels(nodes, edges)
        flat = [node for level in levels for node in level]
        assert set(flat) == set(nodes)
        assert len(flat) == len(set(flat))
        position = {node: idx for idx, node in enumerate(flat)}
        for edge in edges:
            assert position[edge.to_id] < position[edge.from_id]

    @settings(max_examples=200)
    @given(_acyclic_graph())
    def test_every_prerequisite_sits_in_a_strictly_earlier_level(
        self, case: tuple[list[str], list[Edge]]
    ) -> None:
        # This is the property the parallel iterator depends on: within a level
        # nothing waits on anything, so a dependency inside one level would create
        # a dependent before its dependency.
        nodes, edges = case
        levels = topological_levels(nodes, edges)
        level_of = {node: idx for idx, level in enumerate(levels) for node in level}
        for edge in edges:
            assert level_of[edge.to_id] < level_of[edge.from_id]

    @settings(max_examples=200)
    @given(_acyclic_graph())
    def test_levels_are_deterministic_regardless_of_input_order(
        self, case: tuple[list[str], list[Edge]]
    ) -> None:
        nodes, edges = case
        first = topological_levels(nodes, edges)
        second = topological_levels(list(reversed(nodes)), list(reversed(edges)))
        assert first == second
