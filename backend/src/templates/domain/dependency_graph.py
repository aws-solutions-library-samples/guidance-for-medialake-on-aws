"""Dependency graph — DAG build, cycle detection, topological sort. Pure Python.

A package's resolved resources form a directed graph of typed edges. An edge
``{from, to, type}`` means *``from`` depends on / references ``to``*, so ``to``
must be instantiated **before** ``from``. Only ``depends_on`` and ``references``
edges constrain creation order; ``composes``, ``compatible_with``, and
``triggers`` are informational and ignored for ordering (but their endpoints
still appear in the output so every resource is created).

``topological_order`` returns a deterministic creation order (prerequisites
first; ties broken lexicographically by logical id) and raises
:class:`~domain.errors.CircularDependencyError` (``TEMPLATE-006``) when an
ordering cycle exists.

``topological_levels`` returns the same ordering grouped into **levels**: level
*n* contains every resource whose prerequisites all live in levels < *n*. The
import execution shape iterates levels sequentially and the resources
inside one level in parallel, so the level grouping — not the flat order — is
what the plan persists. The two functions agree by construction: flattening the
levels yields a valid topological order.

"""

from __future__ import annotations

import heapq
from collections.abc import Iterable
from dataclasses import dataclass

from domain.errors import CircularDependencyError, InvalidManifestError

__all__ = [
    "EDGE_TYPES",
    "ORDERING_EDGE_TYPES",
    "Edge",
    "find_cycle",
    "topological_levels",
    "topological_order",
]

#: Edge types that constrain creation order (a topological prerequisite).
ORDERING_EDGE_TYPES = frozenset({"depends_on", "references"})

#: All recognized dependency edge types.
EDGE_TYPES = frozenset({"depends_on", "references", "composes", "compatible_with", "triggers"})


@dataclass(frozen=True)
class Edge:
    """A typed dependency edge: ``from_id`` depends on / references ``to_id``."""

    from_id: str
    to_id: str
    type: str = "depends_on"


def _coerce_edge(edge: Edge | dict | tuple | list) -> Edge:
    """Normalize an edge from an ``Edge``, a ``{from,to,type}`` dict, or a 3-tuple."""
    if isinstance(edge, Edge):
        coerced = edge
    elif isinstance(edge, dict):
        try:
            coerced = Edge(edge["from"], edge["to"], edge.get("type", "depends_on"))
        except KeyError as exc:
            raise InvalidManifestError(f"dependency edge missing key: {exc}") from exc
    elif isinstance(edge, (tuple, list)) and len(edge) == 3:
        coerced = Edge(edge[0], edge[1], edge[2])
    else:
        raise InvalidManifestError(f"invalid dependency edge: {edge!r}")

    if coerced.type not in EDGE_TYPES:
        raise InvalidManifestError(
            f"unknown dependency edge type {coerced.type!r}; expected one of {sorted(EDGE_TYPES)}"
        )
    return coerced


def _build_prereqs(
    node_ids: Iterable[str],
    edges: Iterable[Edge | dict | tuple | list],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Build ``prereqs`` (node -> its prerequisites) and ``dependents`` maps.

    The node set is the union of ``node_ids`` and every edge endpoint, so a
    resource connected only by a non-ordering edge still appears.
    """
    nodes: set[str] = set(node_ids)
    coerced = [_coerce_edge(e) for e in edges]
    for edge in coerced:
        nodes.add(edge.from_id)
        nodes.add(edge.to_id)

    prereqs: dict[str, set[str]] = {node: set() for node in nodes}
    dependents: dict[str, set[str]] = {node: set() for node in nodes}

    for edge in coerced:
        if edge.type not in ORDERING_EDGE_TYPES:
            continue
        if edge.from_id == edge.to_id:
            raise CircularDependencyError(
                f"circular dependency detected: {edge.from_id} depends on itself"
            )
        if edge.to_id not in prereqs[edge.from_id]:
            prereqs[edge.from_id].add(edge.to_id)
            dependents[edge.to_id].add(edge.from_id)

    return prereqs, dependents


def topological_order(
    node_ids: Iterable[str],
    edges: Iterable[Edge | dict | tuple | list],
) -> list[str]:
    """Return a deterministic creation order (prerequisites first).

    Raises:
        CircularDependencyError: (``TEMPLATE-006``) when an ordering cycle exists.
        InvalidManifestError: (``TEMPLATE-004``) when an edge is malformed.
    """
    prereqs, dependents = _build_prereqs(node_ids, edges)

    in_degree = {node: len(reqs) for node, reqs in prereqs.items()}
    ready = [node for node, degree in in_degree.items() if degree == 0]
    heapq.heapify(ready)  # lexicographic tie-break for determinism

    order: list[str] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for dependent in sorted(dependents[node]):
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                heapq.heappush(ready, dependent)

    if len(order) != len(prereqs):
        cycle = _find_cycle_in_prereqs(prereqs)
        raise CircularDependencyError("circular dependency detected: " + " -> ".join(cycle))
    return order


def topological_levels(
    node_ids: Iterable[str],
    edges: Iterable[Edge | dict | tuple | list],
) -> list[list[str]]:
    """Group the creation order into levels of independently-creatable resources.

    Level 0 is everything with no prerequisites; level *n* is everything whose
    prerequisites are all in earlier levels. Within a level the order is
    lexicographic, so the plan is byte-stable across runs — a plan written once
    and re-read by every task must not reorder between reads.

    This is the *maximal-parallelism* grouping (a resource sits in the earliest
    level its prerequisites permit), which is what makes level count the real
    depth of the graph rather than an artefact of iteration order.

    Raises:
        CircularDependencyError: (``TEMPLATE-006``) when an ordering cycle exists.
        InvalidManifestError: (``TEMPLATE-004``) when an edge is malformed.
    """
    prereqs, dependents = _build_prereqs(node_ids, edges)

    in_degree = {node: len(reqs) for node, reqs in prereqs.items()}
    frontier = sorted(node for node, degree in in_degree.items() if degree == 0)

    levels: list[list[str]] = []
    placed = 0
    while frontier:
        levels.append(frontier)
        placed += len(frontier)
        nxt: list[str] = []
        for node in frontier:
            for dependent in dependents[node]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    nxt.append(dependent)
        frontier = sorted(nxt)

    if placed != len(prereqs):
        # Same diagnosis as the flat sort — report the cycle, not just the count.
        cycle = _find_cycle_in_prereqs(prereqs)
        raise CircularDependencyError("circular dependency detected: " + " -> ".join(cycle))
    return levels


def find_cycle(
    node_ids: Iterable[str],
    edges: Iterable[Edge | dict | tuple | list],
) -> list[str]:
    """Return one ordering cycle as a path (``[a, b, a]``), or ``[]`` if acyclic."""
    try:
        prereqs, _ = _build_prereqs(node_ids, edges)
    except CircularDependencyError as exc:
        # Self-loop reported eagerly by the builder.
        return [str(exc).rsplit(": ", 1)[-1]]
    return _find_cycle_in_prereqs(prereqs)


def _find_cycle_in_prereqs(prereqs: dict[str, set[str]]) -> list[str]:
    """DFS for a cycle in the prerequisite graph; returns a path or ``[]``."""
    white, gray, black = 0, 1, 2
    color = dict.fromkeys(prereqs, white)
    stack: list[str] = []
    found: list[str] = []

    def visit(node: str) -> bool:
        color[node] = gray
        stack.append(node)
        for nxt in sorted(prereqs[node]):
            if color[nxt] == gray:
                found.extend(stack[stack.index(nxt) :] + [nxt])
                return True
            if color[nxt] == white and visit(nxt):
                return True
        stack.pop()
        color[node] = black
        return False

    for node in sorted(prereqs):
        if color[node] == white and visit(node):
            break
    return found
