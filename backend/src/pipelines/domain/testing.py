"""Pipeline testing — pure graph-subset extraction for partial test runs.

The ``test`` action on the Deploy Lambda lets users execute a pipeline
from an arbitrary starting node, optionally stopping at another node.
This module provides :func:`extract_graph_subset`, the BFS-forward
subgraph extractor that turns ``(configuration, start_from, stop_at)``
into a reduced :class:`~domain.models.PipelineConfiguration` the Deploy
Lambda can compile into an ephemeral SFN state machine.

The module is pure domain logic: it imports no AWS SDKs and performs no
I/O. That keeps the algorithm trivially testable with hypothesis.

Covers:
    * ``start_from`` is always
      included; every edge in the subset has both endpoints in the
      subset.
    * When ``stop_at`` is provided, no node
      reachable only by traversing past ``stop_at`` appears in the
      subset.
"""

from __future__ import annotations

from collections import deque

from domain.models import EdgeConfig, PipelineConfiguration

__all__ = ["SubsetExtractionError", "extract_graph_subset"]


class SubsetExtractionError(ValueError):
    """Raised when the inputs to :func:`extract_graph_subset` are inconsistent.

    Attributes:
        reason: Human-readable diagnostic for the error code.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def extract_graph_subset(
    configuration: PipelineConfiguration,
    start_from: str,
    stop_at: str | None = None,
) -> PipelineConfiguration:
    """Return the forward-reachable subgraph rooted at ``start_from``.

    The extractor performs a breadth-first traversal of ``configuration``
    beginning at the node whose ``instance_id`` matches ``start_from``.
    When ``stop_at`` is provided, the traversal includes ``stop_at`` but
    does not recurse into its outgoing edges — so any node reachable
    only by transiting through ``stop_at`` is excluded.

    The returned :class:`PipelineConfiguration` has:

    * ``nodes`` — every node visited by the BFS, in the original
      ``configuration.nodes`` order.
    * ``edges`` — every edge from the original configuration whose
      ``source`` and ``target`` are both visited.
    * ``settings`` and ``variables`` — copied verbatim from the input.

    Args:
        configuration: The pipeline's full :class:`PipelineConfiguration`.
            Must contain a node whose ``instance_id`` equals
            ``start_from``.
        start_from: Instance ID of the node where execution begins.
        stop_at: Optional instance ID of a node beyond which the
            traversal should not continue. ``stop_at`` itself is
            included in the subset.

    Returns:
        A new :class:`PipelineConfiguration` carrying the forward-reachable
        subgraph. The returned instance is independent of the input —
        mutations to it do not affect ``configuration``.

    Raises:
        SubsetExtractionError: If ``start_from`` (or a non-``None``
            ``stop_at``) does not identify a node in
            ``configuration.nodes``.
    """
    nodes_by_id = {n.instance_id: n for n in configuration.nodes}
    if start_from not in nodes_by_id:
        msg = f"start_from {start_from!r} is not a node in the pipeline"
        raise SubsetExtractionError(msg)
    if stop_at is not None and stop_at not in nodes_by_id:
        msg = f"stop_at {stop_at!r} is not a node in the pipeline"
        raise SubsetExtractionError(msg)

    # Build a forward adjacency list keyed by source instance_id. We
    # preserve the order edges were declared so the resulting subset is
    # deterministic — useful for property tests and snapshot comparisons.
    adjacency: dict[str, list[str]] = {n.instance_id: [] for n in configuration.nodes}
    for edge in configuration.edges:
        if edge.source in adjacency and edge.target in nodes_by_id:
            adjacency[edge.source].append(edge.target)

    visited: set[str] = set()
    queue: deque[str] = deque([start_from])

    while queue:
        current = queue.popleft()
        if current in visited:
            continue
        visited.add(current)
        # ``stop_at`` is included but we do not recurse into its
        # outgoing edges. This is the property tests rely on.
        if stop_at is not None and current == stop_at:
            continue
        for neighbor in adjacency.get(current, []):
            if neighbor not in visited:
                queue.append(neighbor)

    # Preserve original node order within the subset.
    subset_nodes = [n for n in configuration.nodes if n.instance_id in visited]
    subset_edges: list[EdgeConfig] = [
        e for e in configuration.edges if e.source in visited and e.target in visited
    ]

    return PipelineConfiguration(
        nodes=subset_nodes,
        edges=subset_edges,
        settings=configuration.settings,
        variables=configuration.variables,
    )
