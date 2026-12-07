"""Unit tests for pipeline domain graph model.

Tests for the intermediate domain graph model that decouples the
ReactFlow frontend format from the domain/infra layers.

Covers: frontend-agnostic graph abstraction
"""

from __future__ import annotations

from domain.graph import GraphEdge, GraphNode, build_graph
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    alias: str = "",
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    configuration: dict | None = None,
    version: str | None = None,
) -> NodeConfig:
    """Create a minimal NodeConfig for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type=f"test-{category.value}",
        alias=alias or instance_id,
        category=category,
        execution_pattern=execution_pattern,
        position={"x": 100, "y": 200},  # ReactFlow visual property
        configuration=configuration or {},
        version=version,
    )


def _edge(
    source: str,
    target: str,
    data_type: str = "video",
    edge_id: str = "",
    is_primary: bool = False,
) -> EdgeConfig:
    """Create a minimal EdgeConfig for testing."""
    return EdgeConfig(
        id=edge_id or f"e_{source}_{target}",
        source=source,
        source_handle="output-0",  # ReactFlow handle ID
        target=target,
        target_handle="input-0",  # ReactFlow handle ID
        data_type=data_type,
        is_primary=is_primary,
    )


# ---------------------------------------------------------------------------
# build_graph() from NodeConfig objects
# ---------------------------------------------------------------------------


class TestBuildGraphFromNodeConfig:
    """Test build_graph() with NodeConfig/EdgeConfig objects."""

    def test_basic_graph_from_node_configs(self):
        """build_graph strips visual properties from NodeConfig objects."""
        nodes = [
            _node("n_001", NodeCategory.TRIGGER, alias="trigger-1"),
            _node("n_002", NodeCategory.MEDIA_PROCESSING, alias="action-1"),
            _node("n_003", NodeCategory.DATA_TRANSFORMATION, alias="transform-1"),
        ]
        edges = [
            _edge("n_001", "n_002"),
            _edge("n_002", "n_003"),
        ]

        graph = build_graph(nodes, edges)

        assert len(graph.nodes) == 3
        assert len(graph.edges) == 2

        # Verify visual properties are stripped
        trigger_node = graph.get_node("n_001")
        assert trigger_node is not None
        assert trigger_node.instance_id == "n_001"
        assert trigger_node.alias == "trigger-1"
        assert trigger_node.category == "trigger"
        assert trigger_node.execution_pattern == "lambda"

    def test_node_type_preserved(self):
        """build_graph preserves node_type field."""
        nodes = [_node("n_001", NodeCategory.CONTENT_ANALYSIS, alias="ai-node")]
        graph = build_graph(nodes, [])

        assert graph.nodes[0].node_type == "test-content_analysis"

    def test_category_enum_converted_to_string(self):
        """NodeCategory enum values become plain strings."""
        nodes = [
            _node("n_001", NodeCategory.TRIGGER),
            _node("n_002", NodeCategory.ASSET_OPERATIONS),
        ]
        graph = build_graph(nodes, [])

        assert graph.nodes[0].category == "trigger"
        assert graph.nodes[1].category == "asset_operations"

    def test_execution_pattern_enum_converted_to_string(self):
        """ExecutionPattern enum values become plain strings."""
        nodes = [
            _node("n_001", execution_pattern=ExecutionPattern.ECS_FARGATE),
        ]
        graph = build_graph(nodes, [])

        assert graph.nodes[0].execution_pattern == "ecs_fargate"

    def test_version_preserved(self):
        """build_graph preserves version field."""
        nodes = [_node("n_001", version="1.2.0")]
        graph = build_graph(nodes, [])

        assert graph.nodes[0].version == "1.2.0"

    def test_configuration_preserved(self):
        """build_graph preserves configuration dict."""
        config = {"timeout": 30, "memory": 512}
        nodes = [_node("n_001", configuration=config)]
        graph = build_graph(nodes, [])

        assert graph.nodes[0].configuration == config

    def test_edge_strips_handle_data(self):
        """build_graph strips source_handle/target_handle from edges."""
        edges = [_edge("n_001", "n_002", data_type="audio", is_primary=True)]
        graph = build_graph([_node("n_001"), _node("n_002")], edges)

        assert len(graph.edges) == 1
        edge = graph.edges[0]
        assert edge.source == "n_001"
        assert edge.target == "n_002"
        assert edge.data_type == "audio"
        assert edge.is_primary is True
        # No source_handle or target_handle attributes
        assert not hasattr(edge, "source_handle")
        assert not hasattr(edge, "target_handle")

    def test_empty_graph(self):
        """build_graph handles empty inputs."""
        graph = build_graph([], [])
        assert graph.nodes == []
        assert graph.edges == []


# ---------------------------------------------------------------------------
# build_graph() from dicts
# ---------------------------------------------------------------------------


class TestBuildGraphFromDicts:
    """Test build_graph() with raw dict inputs."""

    def test_basic_graph_from_dicts(self):
        """build_graph works with dict-based node/edge definitions."""
        nodes = [
            {
                "instance_id": "n_abc",
                "node_type": "s3-upload",
                "alias": "upload-step",
                "category": "media_processing",
                "execution_pattern": "lambda",
                "configuration": {"bucket": "my-bucket"},
            },
            {
                "instance_id": "n_def",
                "node_type": "transform-resize",
                "alias": "resize-step",
                "category": "data_transformation",
                "execution_pattern": "ecs_fargate",
                "version": "2.0.0",
            },
        ]
        edges = [
            {
                "id": "e_abc_def",
                "source": "n_abc",
                "target": "n_def",
                "data_type": "image",
                "is_primary": True,
            }
        ]

        graph = build_graph(nodes, edges)

        assert len(graph.nodes) == 2
        assert len(graph.edges) == 1

        node_a = graph.get_node("n_abc")
        assert node_a is not None
        assert node_a.alias == "upload-step"
        assert node_a.configuration == {"bucket": "my-bucket"}

        node_b = graph.get_node("n_def")
        assert node_b is not None
        assert node_b.version == "2.0.0"
        assert node_b.execution_pattern == "ecs_fargate"

    def test_dict_defaults(self):
        """Dict nodes get sensible defaults for optional fields."""
        nodes = [
            {
                "instance_id": "n_min",
                "node_type": "minimal",
            }
        ]
        graph = build_graph(nodes, [])

        node = graph.nodes[0]
        assert node.category == "media_processing"  # default
        assert node.execution_pattern == "lambda"  # default
        assert node.alias == "n_min"  # defaults to instance_id
        assert node.configuration == {}
        assert node.version is None
        assert node.retry_policy is None

    def test_dict_edge_defaults(self):
        """Dict edges get defaults for optional fields."""
        edges = [
            {
                "id": "e_1",
                "source": "n_a",
                "target": "n_b",
            }
        ]
        graph = build_graph(
            [{"instance_id": "n_a", "node_type": "a"}, {"instance_id": "n_b", "node_type": "b"}],
            edges,
        )

        edge = graph.edges[0]
        assert edge.data_type == "any"  # default
        assert edge.condition is None
        assert edge.is_primary is True  # default

    def test_dict_with_retry_policy(self):
        """Dict nodes with retry_policy dict are preserved."""
        retry = {"max_attempts": 5, "backoff_rate": 3.0, "interval_seconds": 10}
        nodes = [
            {
                "instance_id": "n_r",
                "node_type": "retryable",
                "retry_policy": retry,
            }
        ]
        graph = build_graph(nodes, [])
        assert graph.nodes[0].retry_policy == retry


# ---------------------------------------------------------------------------
# PipelineGraph.adjacency
# ---------------------------------------------------------------------------


class TestPipelineGraphAdjacency:
    """Test PipelineGraph.adjacency property."""

    def test_linear_chain(self):
        """Adjacency for A → B → C."""
        nodes = [
            _node("n_a", alias="A"),
            _node("n_b", alias="B"),
            _node("n_c", alias="C"),
        ]
        edges = [_edge("n_a", "n_b"), _edge("n_b", "n_c")]
        graph = build_graph(nodes, edges)

        adj = graph.adjacency
        assert adj["n_a"] == ["n_b"]
        assert adj["n_b"] == ["n_c"]
        assert adj["n_c"] == []

    def test_diamond_graph(self):
        """Adjacency for diamond: A → B, A → C, B → D, C → D."""
        nodes = [_node(f"n_{x}") for x in "abcd"]
        edges = [
            _edge("n_a", "n_b"),
            _edge("n_a", "n_c"),
            _edge("n_b", "n_d"),
            _edge("n_c", "n_d"),
        ]
        graph = build_graph(nodes, edges)

        adj = graph.adjacency
        assert set(adj["n_a"]) == {"n_b", "n_c"}
        assert adj["n_b"] == ["n_d"]
        assert adj["n_c"] == ["n_d"]
        assert adj["n_d"] == []

    def test_isolated_node(self):
        """Isolated nodes appear in adjacency with empty list."""
        nodes = [_node("n_alone")]
        graph = build_graph(nodes, [])

        adj = graph.adjacency
        assert adj == {"n_alone": []}


# ---------------------------------------------------------------------------
# PipelineGraph.in_degree
# ---------------------------------------------------------------------------


class TestPipelineGraphInDegree:
    """Test PipelineGraph.in_degree property."""

    def test_linear_chain_in_degree(self):
        """In-degree for A → B → C: A=0, B=1, C=1."""
        nodes = [_node("n_a"), _node("n_b"), _node("n_c")]
        edges = [_edge("n_a", "n_b"), _edge("n_b", "n_c")]
        graph = build_graph(nodes, edges)

        deg = graph.in_degree
        assert deg["n_a"] == 0
        assert deg["n_b"] == 1
        assert deg["n_c"] == 1

    def test_diamond_in_degree(self):
        """In-degree for diamond: D has in-degree 2."""
        nodes = [_node(f"n_{x}") for x in "abcd"]
        edges = [
            _edge("n_a", "n_b"),
            _edge("n_a", "n_c"),
            _edge("n_b", "n_d"),
            _edge("n_c", "n_d"),
        ]
        graph = build_graph(nodes, edges)

        deg = graph.in_degree
        assert deg["n_a"] == 0
        assert deg["n_b"] == 1
        assert deg["n_c"] == 1
        assert deg["n_d"] == 2


# ---------------------------------------------------------------------------
# PipelineGraph.trigger_nodes
# ---------------------------------------------------------------------------


class TestPipelineGraphTriggerNodes:
    """Test PipelineGraph.trigger_nodes property."""

    def test_identifies_trigger_nodes(self):
        """trigger_nodes returns only nodes with category='trigger'."""
        nodes = [
            _node("n_t1", NodeCategory.TRIGGER, alias="trigger-1"),
            _node("n_a1", NodeCategory.MEDIA_PROCESSING, alias="action-1"),
            _node("n_t2", NodeCategory.TRIGGER, alias="trigger-2"),
        ]
        graph = build_graph(nodes, [])

        triggers = graph.trigger_nodes
        assert len(triggers) == 2
        assert {t.instance_id for t in triggers} == {"n_t1", "n_t2"}

    def test_no_trigger_nodes(self):
        """trigger_nodes returns empty list if no triggers exist."""
        nodes = [_node("n_a", NodeCategory.MEDIA_PROCESSING)]
        graph = build_graph(nodes, [])

        assert graph.trigger_nodes == []


# ---------------------------------------------------------------------------
# PipelineGraph.execution_nodes
# ---------------------------------------------------------------------------


class TestPipelineGraphExecutionNodes:
    """Test PipelineGraph.execution_nodes property."""

    def test_excludes_triggers(self):
        """execution_nodes excludes trigger-category nodes."""
        nodes = [
            _node("n_t", NodeCategory.TRIGGER),
            _node("n_a", NodeCategory.MEDIA_PROCESSING),
            _node("n_f", NodeCategory.FLOW),
        ]
        graph = build_graph(nodes, [])

        exec_nodes = graph.execution_nodes
        assert len(exec_nodes) == 2
        assert {n.instance_id for n in exec_nodes} == {"n_a", "n_f"}


# ---------------------------------------------------------------------------
# PipelineGraph.terminal_nodes
# ---------------------------------------------------------------------------


class TestPipelineGraphTerminalNodes:
    """Test PipelineGraph.terminal_nodes property."""

    def test_identifies_terminal_nodes(self):
        """terminal_nodes returns nodes with no outgoing edges."""
        nodes = [_node("n_a"), _node("n_b"), _node("n_c")]
        edges = [_edge("n_a", "n_b")]  # n_b and n_c are never sources
        graph = build_graph(nodes, edges)

        terminals = graph.terminal_nodes
        terminal_ids = {n.instance_id for n in terminals}
        # n_b has no outgoing edge, n_c has no outgoing edge
        assert terminal_ids == {"n_b", "n_c"}

    def test_linear_chain_terminal(self):
        """In A → B → C, only C is terminal."""
        nodes = [_node("n_a"), _node("n_b"), _node("n_c")]
        edges = [_edge("n_a", "n_b"), _edge("n_b", "n_c")]
        graph = build_graph(nodes, edges)

        terminals = graph.terminal_nodes
        assert len(terminals) == 1
        assert terminals[0].instance_id == "n_c"

    def test_all_nodes_are_terminal(self):
        """Nodes with no edges are all terminal."""
        nodes = [_node("n_a"), _node("n_b")]
        graph = build_graph(nodes, [])

        terminals = graph.terminal_nodes
        assert len(terminals) == 2


# ---------------------------------------------------------------------------
# PipelineGraph.get_node
# ---------------------------------------------------------------------------


class TestPipelineGraphGetNode:
    """Test PipelineGraph.get_node() method."""

    def test_found(self):
        """get_node returns the matching GraphNode."""
        nodes = [_node("n_x", alias="x-node")]
        graph = build_graph(nodes, [])

        result = graph.get_node("n_x")
        assert result is not None
        assert result.alias == "x-node"

    def test_not_found(self):
        """get_node returns None for unknown instance_id."""
        graph = build_graph([_node("n_a")], [])
        assert graph.get_node("n_missing") is None


# ---------------------------------------------------------------------------
# PipelineGraph.node_map
# ---------------------------------------------------------------------------


class TestPipelineGraphNodeMap:
    """Test PipelineGraph.node_map property."""

    def test_returns_mapping(self):
        """node_map returns dict of instance_id → GraphNode."""
        nodes = [_node("n_1", alias="first"), _node("n_2", alias="second")]
        graph = build_graph(nodes, [])

        nm = graph.node_map
        assert "n_1" in nm
        assert "n_2" in nm
        assert nm["n_1"].alias == "first"
        assert nm["n_2"].alias == "second"


# ---------------------------------------------------------------------------
# GraphNode / GraphEdge immutability
# ---------------------------------------------------------------------------


class TestGraphImmutability:
    """Test that GraphNode and GraphEdge are frozen dataclasses."""

    def test_graph_node_is_frozen(self):
        """GraphNode instances are immutable."""
        node = GraphNode(
            instance_id="n_1",
            node_type="test",
            category="media_processing",
            execution_pattern="lambda",
            alias="test-node",
        )
        try:
            node.alias = "mutated"  # type: ignore[misc]
            raise AssertionError("Should have raised FrozenInstanceError")
        except Exception:
            pass  # Expected — frozen dataclass

    def test_graph_edge_is_frozen(self):
        """GraphEdge instances are immutable."""
        edge = GraphEdge(id="e_1", source="n_a", target="n_b")
        try:
            edge.source = "n_c"  # type: ignore[misc]
            raise AssertionError("Should have raised FrozenInstanceError")
        except Exception:
            pass  # Expected — frozen dataclass
