"""Property-based and unit tests for cross-pipeline trigger cycle detection.

Tests the cycle detection module that uses DFS with path tracking to detect
circular dependencies in cross-pipeline trigger chains.

"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src/pipelines is importable
_src = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _src not in sys.path:
    sys.path.insert(0, _src)

from pipelines.domain.trigger_cycle_detection import detect_trigger_cycles

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Pipeline IDs: short alphanumeric strings
pipeline_id_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N")),
    min_size=1,
    max_size=16,
)


@st.composite
def cyclic_graph_st(draw: st.DrawFn):
    """Generate a graph that is guaranteed to have a cycle.

    Strategy: Generate a chain of unique pipeline IDs, then the pipeline
    being deployed listens to the last node in the chain, and the last
    node listens to the first (the pipeline being deployed), forming a
    cycle.

    Example with chain_size=3: pipeline_id → A → B → pipeline_id (cycle)
    """
    # Generate 1-5 intermediate pipeline IDs for the chain
    chain_size = draw(st.integers(min_value=1, max_value=5))
    chain_ids = draw(
        st.lists(
            pipeline_id_st,
            min_size=chain_size,
            max_size=chain_size,
            unique=True,
        )
    )

    # The pipeline being deployed
    pipeline_id = draw(pipeline_id_st.filter(lambda x: x not in chain_ids))

    # Build the existing graph: each chain node listens to the next,
    # and the last chain node listens back to pipeline_id.
    all_pipeline_triggers: dict[str, list[str]] = {}
    for i in range(len(chain_ids) - 1):
        all_pipeline_triggers[chain_ids[i]] = [chain_ids[i + 1]]
    # Last chain node listens to pipeline_id (closing the cycle)
    all_pipeline_triggers[chain_ids[-1]] = [pipeline_id]

    # pipeline_id listens to the first chain node
    source_pipeline_ids = [chain_ids[0]]

    return pipeline_id, source_pipeline_ids, all_pipeline_triggers


@st.composite
def acyclic_graph_st(draw: st.DrawFn):
    """Generate a graph that is guaranteed to be acyclic (a DAG).

    Strategy: Generate a list of unique pipeline IDs with a total ordering.
    Only allow edges from lower-indexed to higher-indexed nodes, which
    guarantees no cycles are possible.
    """
    # Generate 2-8 unique pipeline IDs
    num_nodes = draw(st.integers(min_value=2, max_value=8))
    all_ids = draw(
        st.lists(
            pipeline_id_st,
            min_size=num_nodes,
            max_size=num_nodes,
            unique=True,
        )
    )

    pipeline_id = all_ids[0]  # The pipeline being deployed (index 0)

    # Build edges: each node can only point to higher-indexed nodes
    all_pipeline_triggers: dict[str, list[str]] = {}
    for i in range(1, len(all_ids)):
        # Each existing node may have edges to nodes with higher indices
        higher_ids = all_ids[i + 1 :]
        if higher_ids:
            edges = draw(
                st.lists(
                    st.sampled_from(higher_ids),
                    min_size=0,
                    max_size=min(3, len(higher_ids)),
                    unique=True,
                )
            )
            if edges:
                all_pipeline_triggers[all_ids[i]] = edges

    # pipeline_id (index 0) can only listen to higher-indexed nodes
    higher_ids = all_ids[1:]
    source_pipeline_ids = draw(
        st.lists(
            st.sampled_from(higher_ids),
            min_size=0,
            max_size=min(3, len(higher_ids)),
            unique=True,
        )
    )

    return pipeline_id, source_pipeline_ids, all_pipeline_triggers


# ---------------------------------------------------------------------------
# Cycle Detection Soundness
# ---------------------------------------------------------------------------


class TestCycleDetectionSoundness:
    """Cycle Detection Soundness.

    For any cross-pipeline trigger dependency graph that contains a cycle,
    detect_trigger_cycles SHALL return a non-null cycle path.

    """

    @settings(max_examples=200, deadline=None)
    @given(data=cyclic_graph_st())
    def test_cyclic_graph_returns_non_null_path(
        self,
        data: tuple[str, list[str], dict[str, list[str]]],
    ):
        """

        Graphs with guaranteed cycles always return a non-None cycle path.
        """
        pipeline_id, source_pipeline_ids, all_pipeline_triggers = data
        result = detect_trigger_cycles(pipeline_id, source_pipeline_ids, all_pipeline_triggers)

        assert result is not None, (
            f"Expected cycle path for pipeline_id={pipeline_id}, "
            f"sources={source_pipeline_ids}, graph={all_pipeline_triggers}"
        )
        # The cycle path should have at least 2 elements (e.g., [A, A] for self-cycle)
        assert len(result) >= 2, f"Cycle path too short: {result}"
        # First and last element should be the same (cycle closes)
        assert result[0] == result[-1], (
            f"Cycle path should start and end with the same node: {result}"
        )


# ---------------------------------------------------------------------------
# Cycle Detection Completeness
# ---------------------------------------------------------------------------


class TestCycleDetectionCompleteness:
    """Cycle Detection Completeness.

    For any acyclic cross-pipeline trigger dependency graph,
    detect_trigger_cycles SHALL return None.

    """

    @settings(max_examples=200, deadline=None)
    @given(data=acyclic_graph_st())
    def test_acyclic_graph_returns_null(
        self,
        data: tuple[str, list[str], dict[str, list[str]]],
    ):
        """

        DAGs (acyclic graphs) always return None.
        """
        pipeline_id, source_pipeline_ids, all_pipeline_triggers = data
        result = detect_trigger_cycles(pipeline_id, source_pipeline_ids, all_pipeline_triggers)

        assert result is None, (
            f"Expected None for acyclic graph, got cycle path: {result}. "
            f"pipeline_id={pipeline_id}, sources={source_pipeline_ids}, "
            f"graph={all_pipeline_triggers}"
        )


# ---------------------------------------------------------------------------
# Unit tests for edge cases
# ---------------------------------------------------------------------------


class TestCycleDetectionEdgeCases:
    """Unit tests for cycle detection edge cases."""

    def test_self_cycle(self):
        """

        A pipeline that listens to itself (A→A) is detected as a cycle.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["A"],
            all_pipeline_triggers={},
        )
        assert result is not None
        assert result[0] == result[-1] == "A"

    def test_empty_graph_no_cycle(self):
        """

        An empty dependency graph (no triggers) returns None.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=[],
            all_pipeline_triggers={},
        )
        assert result is None

    def test_single_pipeline_no_triggers(self):
        """

        A single pipeline with no trigger sources returns None.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=[],
            all_pipeline_triggers={"B": ["C"], "C": []},
        )
        assert result is None

    def test_input_data_not_modified(self):
        """

        The function does not modify the input all_pipeline_triggers dict.
        """
        original_triggers = {"B": ["C"], "C": ["D"]}
        triggers_copy = copy.deepcopy(original_triggers)

        detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["B"],
            all_pipeline_triggers=original_triggers,
        )

        assert original_triggers == triggers_copy, (
            "all_pipeline_triggers should not be modified by detect_trigger_cycles"
        )

    def test_simple_two_node_cycle(self):
        """

        A→B→A cycle is detected.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["B"],
            all_pipeline_triggers={"B": ["A"]},
        )
        assert result is not None
        assert result[0] == result[-1]

    def test_three_node_cycle(self):
        """

        A→B→C→A cycle is detected.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["B"],
            all_pipeline_triggers={"B": ["C"], "C": ["A"]},
        )
        assert result is not None
        assert result[0] == result[-1]

    def test_long_chain_no_cycle(self):
        """

        A long chain A→B→C→D→E with no back-edges returns None.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["B"],
            all_pipeline_triggers={"B": ["C"], "C": ["D"], "D": ["E"]},
        )
        assert result is None

    def test_diamond_dag_no_cycle(self):
        """

        A diamond-shaped DAG (A→B, A→C, B→D, C→D) returns None.
        """
        result = detect_trigger_cycles(
            pipeline_id="A",
            source_pipeline_ids=["B", "C"],
            all_pipeline_triggers={"B": ["D"], "C": ["D"]},
        )
        assert result is None
