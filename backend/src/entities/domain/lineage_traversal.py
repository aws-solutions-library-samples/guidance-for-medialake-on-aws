"""Derivation-tree traversal — pure BFS over the run-graph.

The explorer's bounded, access-honest walk: representation → producing
NodeRun → CONSUMED inputs → their producers (upstream) and GENERATED
outputs → consuming NodeRuns → their outputs (downstream), including
SPAWNED composition edges.

Pure Python — no AWS imports. The gateway injects a ``neighbor_fn`` that
answers one BFS level at a time; this module owns:

- cycle-safe visited tracking (a vertex is expanded at most once);
- depth annotations and the depth cap;
- the per-request vertex budget with an honest ``truncated`` marker
  (degradation is truncation, never timeout or error);
- per-vertex access honesty: unreadable vertices become
  ``{redacted: true}`` stubs **with their edges intact**, and traversal
  continues THROUGH them so a hidden middle step never truncates the
  visible tree (cardinality always honest, never omissions);
- ``is_test`` exclusion by default (opt-in flag).

"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: Vertex kinds the traversal exposes (graph labels → API types).
VERTEX_TYPES = {
    "Representation": "representation",
    "NodeRun": "node_run",
    "PipelineRun": "pipeline_run",
}


@dataclass
class NeighborRecord:
    """One edge + neighbor vertex returned by the gateway for a BFS level."""

    from_id: str
    to_id: str
    edge_label: str  # CONSUMED | GENERATED | SPAWNED | PRODUCED_BY | HAS_STEP
    neighbor_id: str
    neighbor_label: str  # Representation | NodeRun | PipelineRun
    neighbor_props: dict[str, Any] = field(default_factory=dict)


@dataclass
class TraversalVertex:
    """A traversed vertex with its depth annotation.

    ``properties`` carry the event-derived record verbatim (lineage
    fidelity: timestamps come from the projected events, never recomputed).
    Redacted vertices expose ONLY id/type/depth — identity-free stubs.
    """

    vertex_id: str
    vertex_type: str  # representation | node_run | pipeline_run
    depth: int
    redacted: bool = False
    properties: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        if self.redacted:
            return {
                "vertex_id": self.vertex_id,
                "vertex_type": self.vertex_type,
                "depth": self.depth,
                "redacted": True,
            }
        return {
            "vertex_id": self.vertex_id,
            "vertex_type": self.vertex_type,
            "depth": self.depth,
            "redacted": False,
            "properties": self.properties,
        }


@dataclass
class TraversalEdge:
    """A directed run-graph edge between two traversed vertices."""

    from_id: str
    to_id: str
    label: str

    def to_dict(self) -> dict[str, Any]:
        return {"from": self.from_id, "to": self.to_id, "label": self.label}


@dataclass
class TraversalResult:
    """Bounded traversal outcome: vertices with depths, edges, honesty flags."""

    vertices: list[TraversalVertex] = field(default_factory=list)
    edges: list[TraversalEdge] = field(default_factory=list)
    truncated: bool = False
    max_depth_reached: int = 0


def traverse(
    seed_id: str,
    neighbor_fn: Callable[[list[str]], list[NeighborRecord]],
    *,
    max_depth: int,
    vertex_budget: int,
    is_readable: Callable[[str, dict[str, Any]], bool],
    include_test: bool = False,
    seed_label: str = "Representation",
    seed_props: dict[str, Any] | None = None,
) -> TraversalResult:
    """Cycle-safe BFS from ``seed_id`` over the run-graph.

    Args:
        seed_id: The seed vertex id (already resolved by the caller).
        neighbor_fn: Answers one BFS level: frontier ids → neighbor records
            (direction-specific — the gateway compiles upstream/downstream
            into the right edge patterns).
        max_depth: Depth cap (hops from the seed). Vertices AT the cap are
            returned but not expanded; a non-empty unexpanded frontier sets
            ``truncated``.
        vertex_budget: Per-request vertex cap. Hitting it stops expansion
            with ``truncated=True`` — honest degradation, never an error.
        is_readable: ``(vertex_label, props) -> bool`` access check applied
            independently per vertex. Unreadable vertices become redacted
            stubs but are still expanded (traversal continues through).
        include_test: When False (default), NodeRun vertices flagged
            ``is_test`` are excluded — the walk behaves as if the graph
            held no test runs (their edges are not followed).
        seed_label: Graph label of the seed vertex.
        seed_props: Pre-fetched seed properties (annotated at depth 0).

    Returns:
        TraversalResult with deterministic ordering (BFS level order,
        neighbors sorted by vertex id within each level).
    """
    result = TraversalResult()

    visited: set[str] = {seed_id}
    seen_edges: set[tuple[str, str, str]] = set()

    seed_readable = is_readable(seed_label, seed_props or {})
    result.vertices.append(
        TraversalVertex(
            vertex_id=seed_id,
            vertex_type=VERTEX_TYPES.get(seed_label, seed_label.lower()),
            depth=0,
            redacted=not seed_readable,
            properties=dict(seed_props or {}),
        )
    )

    frontier: deque[str] = deque([seed_id])
    depth = 0

    while frontier and depth < max_depth:
        depth += 1
        level_ids = sorted(frontier)
        frontier.clear()

        records = neighbor_fn(level_ids)
        # Deterministic ordering: sort by neighbor id, then edge identity.
        records = sorted(records, key=lambda r: (r.neighbor_id, r.from_id, r.to_id, r.edge_label))

        for record in records:
            # Test-run exclusion (opt-in): a test NodeRun neither appears
            # nor gets its edges followed.
            if (
                not include_test
                and record.neighbor_label == "NodeRun"
                and bool(record.neighbor_props.get("is_test", False))
            ):
                continue

            edge_key = (record.from_id, record.to_id, record.edge_label)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                result.edges.append(
                    TraversalEdge(
                        from_id=record.from_id,
                        to_id=record.to_id,
                        label=record.edge_label,
                    )
                )

            if record.neighbor_id in visited:
                continue  # cycle-safe: expanded at most once

            if len(result.vertices) >= vertex_budget:
                # Budget exhausted — stop adding vertices; edges already
                # collected for this record stay (topology stays honest).
                result.truncated = True
                continue

            visited.add(record.neighbor_id)
            readable = is_readable(record.neighbor_label, record.neighbor_props)
            result.vertices.append(
                TraversalVertex(
                    vertex_id=record.neighbor_id,
                    vertex_type=VERTEX_TYPES.get(
                        record.neighbor_label, record.neighbor_label.lower()
                    ),
                    depth=depth,
                    redacted=not readable,
                    properties=dict(record.neighbor_props),
                )
            )
            result.max_depth_reached = depth
            # Traversal continues THROUGH redacted vertices — a hidden
            # middle step never truncates the visible tree.
            frontier.append(record.neighbor_id)

    if frontier and depth >= max_depth:
        # Unexpanded frontier at the depth cap — more tree exists.
        result.truncated = True

    return result
