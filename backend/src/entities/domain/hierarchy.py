"""Ancestry walker — pure Python, no AWS imports.

Materializes the breadcrumb ancestry chains for an entity page from the
registry's hierarchy-contract classification: a relationship type with
``hierarchy=True`` forms parent/child chains where — by the semantic
convention — **the TARGET endpoint is the parent** (``part-of`` points up).

A *parent edge* is therefore a FORWARD (``REL#{child}#…``) row whose
``relationship_type`` is one of the hierarchy types; the row's ``target_id``
names the parent. The walker climbs one chain per hierarchy type that has at
least one parent edge from the page entity, applying three determinism rules:

1. **Oldest-edge parent selection** — when an entity has several parent edges
   of the same type (a diamond), the edge with the earliest ``created_at``
   wins; a ``created_at`` tie breaks on ascending ``relationship_id`` (total
   determinism — no dict-order or storage-order dependence).
2. **Depth cap** — at most ``max_depth`` hops (chain elements); the page
   entity itself is NOT counted. Capping mid-chain sets ``truncated=True``.
3. **Cycle truncation** — a visited set (page entity included) stops the walk
   BEFORE re-adding an already-visited node, also ``truncated=True``.

A parent whose display row is missing or soft-deleted becomes a **tombstone**
element (``tombstone=True``, known fields retained) and the walk CONTINUES
through it — the edge is truth; display is a projection.

I/O rides two caller-supplied callables so the module stays AWS-free:
``fetch_parent_edges(entity_id) -> list[edge dict]`` (forward REL# rows with
``relationship_type`` / ``target_id`` / ``created_at`` / ``relationship_id``)
and ``fetch_display(entity_id) -> dict | None`` (``{title, entity_type_id,
tombstone}``; ``None`` = no row).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = ["build_ancestry"]


def _oldest_parent_edge(
    edges: list[dict[str, Any]], relationship_type: str
) -> dict[str, Any] | None:
    """Pick the parent edge for one hop: earliest ``created_at``, then
    ascending ``relationship_id`` (the pinned tiebreak)."""
    candidates = [e for e in edges if e.get("relationship_type") == relationship_type]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda e: (str(e.get("created_at") or ""), str(e.get("relationship_id") or "")),
    )


def build_ancestry(
    entity_id: str,
    *,
    hierarchy_types: set[str],
    fetch_parent_edges: Callable[[str], list[dict[str, Any]]],
    fetch_display: Callable[[str], dict[str, Any] | None],
    max_depth: int = 5,
) -> list[dict[str, Any]]:
    """Build the per-relationship-type ancestry chains for ``entity_id``.

    Returns a list (sorted by relationship type for deterministic output) of::

        {
            "relationship_type": str,
            "truncated": bool,   # depth cap hit OR cycle stopped the walk
            "chain": [           # parents upward, nearest first, <= max_depth
                {"entity_id", "title", "entity_type_id", "tombstone"},
                ...
            ],
        }

    Types with no parent edge from the page entity produce no entry; an empty
    ``hierarchy_types`` set yields ``[]``.
    """
    ancestry: list[dict[str, Any]] = []
    for relationship_type in sorted(hierarchy_types):
        chain: list[dict[str, Any]] = []
        truncated = False
        has_parent_edge = False
        visited: set[str] = {entity_id}
        current = entity_id

        while len(chain) < max_depth:
            edge = _oldest_parent_edge(fetch_parent_edges(current), relationship_type)
            if edge is None:
                break  # top of the chain — clean stop, not a truncation
            if current == entity_id:
                has_parent_edge = True
            parent_id = str(edge.get("target_id") or "")
            if not parent_id or parent_id in visited:
                # Cycle (self-link or longer loop): stop BEFORE re-adding.
                truncated = True
                break
            display = fetch_display(parent_id)
            if display is None:
                # Missing display row — the edge is truth: tombstone, continue.
                element = {
                    "entity_id": parent_id,
                    "title": None,
                    "entity_type_id": None,
                    "tombstone": True,
                }
            else:
                element = {
                    "entity_id": parent_id,
                    "title": display.get("title"),
                    "entity_type_id": display.get("entity_type_id"),
                    "tombstone": bool(display.get("tombstone", False)),
                }
            chain.append(element)
            visited.add(parent_id)
            current = parent_id
        else:
            # Depth cap reached: truncated only if the walk WOULD continue.
            if _oldest_parent_edge(fetch_parent_edges(current), relationship_type) is not None:
                truncated = True

        # One chain per hierarchy type that has >=1 parent edge from the page
        # entity — including the degenerate self-cycle (empty, truncated).
        if has_parent_edge:
            ancestry.append(
                {
                    "relationship_type": relationship_type,
                    "truncated": truncated,
                    "chain": chain,
                }
            )
    return ancestry
