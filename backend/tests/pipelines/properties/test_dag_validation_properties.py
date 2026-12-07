"""Property-based tests for DAG validation.

Any random valid DAG → no PIPE_006 errors; any graph with a cycle → PIPE_006;
incompatible connections → PIPE_007.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_graph

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_NON_TRIGGER_CATEGORIES = [c for c in NodeCategory if c != NodeCategory.TRIGGER]

node_id_strategy = st.from_regex(r"n_[a-f0-9]{8}", fullmatch=True)

alias_strategy = st.from_regex(r"[a-z]{1,8}", fullmatch=True)

category_strategy = st.sampled_from(list(NodeCategory))

non_trigger_category_strategy = st.sampled_from(_NON_TRIGGER_CATEGORIES)

execution_pattern_strategy = st.sampled_from(list(ExecutionPattern))

compatible_data_type_strategy = st.sampled_from(
    ["video", "audio", "image", "document", "data", "any"]
)

# Data types NOT in the compatible set — will trigger PIPE_007 for
# non-universal category nodes.
incompatible_data_type_strategy = st.from_regex(r"bad_[a-z]{1,6}", fullmatch=True)


def _make_node(instance_id: str, alias: str, category: NodeCategory) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


def _make_edge(
    edge_id: str,
    source: str,
    target: str,
    data_type: str = "any",
) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id,
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type=data_type,
    )


# ---------------------------------------------------------------------------
# Strategy: random valid DAG (no cycles)
#
# We generate N nodes with unique IDs, then only create edges from
# lower-index nodes to higher-index nodes.  This guarantees a topological
# ordering and therefore no cycles.
# ---------------------------------------------------------------------------


@st.composite
def valid_dag_strategy(draw: st.DrawFn):
    """Generate a random valid DAG with 2–20 nodes and forward-only edges."""
    n = draw(st.integers(min_value=2, max_value=20))

    # Generate unique node IDs and aliases
    ids = [f"n_{i:08x}" for i in range(n)]
    aliases = [f"node_{i}" for i in range(n)]
    categories = [draw(non_trigger_category_strategy) for _ in range(n)]

    nodes = [_make_node(ids[i], aliases[i], categories[i]) for i in range(n)]

    # Forward-only edges: source index < target index → guaranteed DAG
    possible_edges = [(i, j) for i in range(n) for j in range(i + 1, n)]
    if possible_edges:
        num_edges = draw(st.integers(min_value=0, max_value=min(len(possible_edges), 30)))
        chosen = draw(
            st.lists(
                st.sampled_from(possible_edges),
                min_size=num_edges,
                max_size=num_edges,
                unique=True,
            )
        )
    else:
        chosen = []

    edges = [
        _make_edge(f"e_{idx}", ids[src], ids[tgt], "any") for idx, (src, tgt) in enumerate(chosen)
    ]

    return nodes, edges


# ---------------------------------------------------------------------------
# Strategy: graph with an intentional cycle
#
# We build a valid chain of ≥2 nodes, then add a back-edge from the last
# node to the first, creating a guaranteed cycle.
# ---------------------------------------------------------------------------


@st.composite
def cyclic_graph_strategy(draw: st.DrawFn):
    """Generate a graph that always contains at least one cycle."""
    n = draw(st.integers(min_value=2, max_value=15))

    ids = [f"n_{i:08x}" for i in range(n)]
    aliases = [f"node_{i}" for i in range(n)]
    categories = [draw(non_trigger_category_strategy) for _ in range(n)]

    nodes = [_make_node(ids[i], aliases[i], categories[i]) for i in range(n)]

    # Chain: 0→1→2→…→(n-1)
    edges = [_make_edge(f"e_{i}", ids[i], ids[i + 1], "any") for i in range(n - 1)]

    # Back-edge: last → first  →  guaranteed cycle
    edges.append(_make_edge("e_back", ids[n - 1], ids[0], "any"))

    return nodes, edges


# ---------------------------------------------------------------------------
# Strategy: graph with incompatible connection types
#
# We pick two non-universal-category nodes (action, integration, compute, ai,
# approval) and connect them with a data type NOT in COMPATIBLE_DATA_TYPES.
# ---------------------------------------------------------------------------

_NON_UNIVERSAL_CATEGORIES = [
    NodeCategory.MEDIA_PROCESSING,
    NodeCategory.ASSET_OPERATIONS,
    NodeCategory.MEDIA_PROCESSING,
    NodeCategory.CONTENT_ANALYSIS,
    NodeCategory.REVIEW,
]


@st.composite
def incompatible_connection_strategy(draw: st.DrawFn):
    """Generate a 2-node graph with an incompatible edge data type."""
    src_cat = draw(st.sampled_from(_NON_UNIVERSAL_CATEGORIES))
    tgt_cat = draw(st.sampled_from(_NON_UNIVERSAL_CATEGORIES))
    bad_type = draw(incompatible_data_type_strategy)

    nodes = [
        _make_node("n_00000001", "source_node", src_cat),
        _make_node("n_00000002", "target_node", tgt_cat),
    ]
    edges = [_make_edge("e_0", "n_00000001", "n_00000002", bad_type)]

    return nodes, edges


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestDAGInvariant:
    """DAG Invariant."""

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_strategy())
    def test_valid_dag_has_no_cycle_errors(self, dag):
        """

        For any randomly generated valid DAG (forward-only edges),
        validate_graph() must NOT produce PIPE_006 (cycle detected).
        """
        nodes, edges = dag
        result = validate_graph(nodes, edges)
        error_codes = [e.code for e in result.errors]
        assert "PIPE_006" not in error_codes, (
            f"Valid DAG incorrectly flagged as cyclic. "
            f"Nodes: {[n.instance_id for n in nodes]}, "
            f"Edges: [(e.source, e.target) for e in edges]"
        )

    @settings(max_examples=200, deadline=None)
    @given(graph=cyclic_graph_strategy())
    def test_cyclic_graph_produces_pipe_006(self, graph):
        """

        For any graph with an intentionally injected cycle,
        validate_graph() MUST produce PIPE_006.
        """
        nodes, edges = graph
        result = validate_graph(nodes, edges)
        error_codes = [e.code for e in result.errors]
        assert "PIPE_006" in error_codes, (
            f"Cycle not detected. "
            f"Nodes: {[n.instance_id for n in nodes]}, "
            f"Edges: [(e.source, e.target) for e in edges]"
        )

    @settings(max_examples=200, deadline=None)
    @given(graph=incompatible_connection_strategy())
    def test_incompatible_connection_produces_pipe_007(self, graph):
        """

        For any edge with a data type NOT in COMPATIBLE_DATA_TYPES
        connecting two non-universal-category nodes,
        validate_graph() MUST produce PIPE_007.
        """
        nodes, edges = graph
        result = validate_graph(nodes, edges)
        error_codes = [e.code for e in result.errors]
        assert "PIPE_007" in error_codes, (
            f"Incompatible connection not detected. "
            f"Edge data_type='{edges[0].data_type}', "
            f"source_cat={nodes[0].category}, target_cat={nodes[1].category}"
        )
