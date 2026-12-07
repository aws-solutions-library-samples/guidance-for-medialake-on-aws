"""Pipeline domain graph model.

Provides a clean, frontend-agnostic representation of the pipeline DAG
that both domain validation and infrastructure (SFN generation) consume.
Strips ReactFlow-specific visual properties (positions, handles) and
retains only the semantic execution graph.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "PipelineGraph",
    "GraphNode",
    "GraphEdge",
    "build_graph",
]


@dataclass(frozen=True)
class GraphNode:
    """A node in the pipeline execution graph (no visual properties)."""

    instance_id: str
    node_type: str
    category: str
    execution_pattern: str
    alias: str
    version: str | None = None
    configuration: dict = field(default_factory=dict)
    retry_policy: dict | None = None


@dataclass(frozen=True)
class GraphEdge:
    """A directed edge in the pipeline DAG (no handle/position data)."""

    id: str
    source: str  # source instance_id
    target: str  # target instance_id
    data_type: str = "any"
    condition: str | None = None  # for conditional branching
    is_primary: bool = True


@dataclass
class PipelineGraph:
    """Frontend-agnostic pipeline DAG representation."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]

    @property
    def adjacency(self) -> dict[str, list[str]]:
        """Build adjacency list from edges."""
        adj: dict[str, list[str]] = {n.instance_id: [] for n in self.nodes}
        for edge in self.edges:
            if edge.source in adj:
                adj[edge.source].append(edge.target)
        return adj

    @property
    def in_degree(self) -> dict[str, int]:
        """Compute in-degree for topological sort."""
        deg: dict[str, int] = {n.instance_id: 0 for n in self.nodes}
        for edge in self.edges:
            if edge.target in deg:
                deg[edge.target] += 1
        return deg

    @property
    def node_map(self) -> dict[str, GraphNode]:
        """Mapping of instance_id → GraphNode for O(1) lookup."""
        return {n.instance_id: n for n in self.nodes}

    def get_node(self, instance_id: str) -> GraphNode | None:
        """Look up a node by instance_id."""
        for node in self.nodes:
            if node.instance_id == instance_id:
                return node
        return None

    @property
    def trigger_nodes(self) -> list[GraphNode]:
        """Nodes with category 'trigger' (entry points)."""
        return [n for n in self.nodes if n.category == "trigger"]

    @property
    def execution_nodes(self) -> list[GraphNode]:
        """Nodes that are NOT triggers (produce SFN states)."""
        return [n for n in self.nodes if n.category != "trigger"]

    @property
    def terminal_nodes(self) -> list[GraphNode]:
        """Nodes with no outgoing edges."""
        sources = {e.source for e in self.edges}
        return [n for n in self.nodes if n.instance_id not in sources]


def build_graph(nodes: list, edges: list) -> PipelineGraph:
    """Convert NodeConfig/EdgeConfig lists (from PipelineConfiguration) to a PipelineGraph.

    Strips frontend-specific properties (position, handles, visual data)
    and produces a clean domain graph for validation and SFN generation.

    Args:
        nodes: List of NodeConfig objects (or dicts with node fields)
        edges: List of EdgeConfig objects (or dicts with edge fields)

    Returns:
        PipelineGraph with only execution-relevant data
    """
    graph_nodes = []
    for node in nodes:
        # Support both NodeConfig objects and dicts
        if hasattr(node, "instance_id"):
            graph_nodes.append(
                GraphNode(
                    instance_id=node.instance_id,
                    node_type=node.node_type,
                    category=node.category.value
                    if hasattr(node.category, "value")
                    else node.category,
                    execution_pattern=(
                        node.execution_pattern.value
                        if hasattr(node.execution_pattern, "value")
                        else node.execution_pattern
                    ),
                    alias=node.alias or node.instance_id,
                    version=getattr(node, "version", None),
                    configuration=node.configuration or {},
                    retry_policy=(
                        _extract_retry_policy(node.retry_policy) if node.retry_policy else None
                    ),
                )
            )
        else:
            graph_nodes.append(
                GraphNode(
                    instance_id=node["instance_id"],
                    node_type=node["node_type"],
                    category=node.get("category", "media_processing"),
                    execution_pattern=node.get("execution_pattern", "lambda"),
                    alias=node.get("alias", node["instance_id"]),
                    version=node.get("version"),
                    configuration=node.get("configuration", {}),
                    retry_policy=node.get("retry_policy"),
                )
            )

    graph_edges = []
    for edge in edges:
        if hasattr(edge, "source"):
            graph_edges.append(
                GraphEdge(
                    id=edge.id,
                    source=edge.source,
                    target=edge.target,
                    data_type=getattr(edge, "data_type", "any"),
                    condition=getattr(edge, "condition", None),
                    is_primary=getattr(edge, "is_primary", True),
                )
            )
        else:
            graph_edges.append(
                GraphEdge(
                    id=edge["id"],
                    source=edge["source"],
                    target=edge["target"],
                    data_type=edge.get("data_type", "any"),
                    condition=edge.get("condition"),
                    is_primary=edge.get("is_primary", True),
                )
            )

    return PipelineGraph(nodes=graph_nodes, edges=graph_edges)


def _extract_retry_policy(retry_policy: object) -> dict | None:
    """Extract retry policy as a plain dict from various input types."""
    if retry_policy is None:
        return None
    if isinstance(retry_policy, dict):
        return retry_policy
    if hasattr(retry_policy, "model_dump"):
        return retry_policy.model_dump()
    if hasattr(retry_policy, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(retry_policy)
    return None
