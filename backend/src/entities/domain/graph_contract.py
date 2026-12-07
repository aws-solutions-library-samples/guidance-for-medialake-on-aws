"""Shape a Neptune ``GraphResult`` into the pinned graph wire contract.

Pure Python — no AWS imports, no repository, no request object. Everything this
module needs arrives as arguments, which is what makes the whole of the graph
policy (id remapping, leak closure, referential integrity, the node cap, the
per-node edge page) testable without Neptune.

## Why this is a NEW module rather than a change to ``_parse_graph_result``

``graph_gateway._parse_graph_result`` is shared with ``get_asset_graph`` (the
asset-detail modal, already shipped and covered). Tightening its tenant
filter or its edge handling would change that surface too, so the entity graph's
hardening lands here instead and the gateway is untouched.

## The five things the wire contract fixes, in the order they must happen

1. **Ids become navigable.** The gateway's ``node.id`` is the Neptune-INTERNAL
   vertex id (``~id``); the domain entity id lives at ``properties["id"]``, and
   edges reference ``~start``/``~end`` — i.e. internal ids. A consumer could not
   navigate from this payload without knowing that. So nodes are keyed by their
   domain id and edge endpoints are rewritten to domain ids. An edge whose
   endpoint has no domain id cannot be rewritten and is dropped with the rest of
   step 3.
2. **The property bag stops leaking.** The pre-2.1 route forwarded Neptune's
   ``properties`` verbatim, which put ``tenantId`` — and every other raw vertex
   property — on the wire. Nodes now carry a curated, closed field set. This is
   also half of the no-leak rule: a node that does not survive filtering leaks neither its
   existence nor its title, because there is no passthrough left to leak
   through.
3. **Referential integrity.** The gateway drops cross-tenant NODES but never
   the edges that referenced them, so the pre-2.1 payload could carry edges
   pointing at ids absent from ``nodes``. Every edge is dropped unless BOTH
   endpoints survived. Pruning runs again after the cap, because capping removes
   nodes too.
4. **The node cap is enforced server-side** at ``max_nodes`` regardless of what
   the client asked for, and the FOCUS is the walk's root, so it is never the
   node that gets dropped — a neighborhood whose centre was capped away is not a
   neighborhood.
5. **Edges page per node, and every node arrives WITH the edge that reached
   it**, so the truncation arithmetic the modal reports is true. A node carrying
   more than ``edge_page_size`` incident edges ships one page and reports the
   remainder as ``undisplayedEdgeCount``; the payload reports ``loaded``/
   ``total`` nodes. Silence here is the one thing the graph design names explicitly.

   The invariant: **no node in the response has more than ``edge_page_size``
   incident edges present**, and each reports how many of its own were withheld.
   Counts are measured against the edges actually shipped, so a count can never
   contradict the payload carrying it.

## Determinism

Every ordering is explicit (`sorted`), never dict-insertion order, because the
cap makes ordering load-bearing: which 500 of 900 nodes survive must not depend
on how Neptune happened to return them, or the same request answers differently
twice.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.graph_models import GraphEdge, GraphNode, GraphResult

#: Wire ``kind`` vocabulary. Asset vertices reach this graph through the same
#: walk as entities, and the modal
#: deep-links them to asset detail rather than to an entity view, so the
#: distinction has to survive onto the wire.
KIND_ENTITY = "entity"
KIND_ASSET = "asset"

#: Neptune vertex labels that mean "this is an asset, not an entity".
_ASSET_LABELS = frozenset({"Asset", "asset"})

#: The vertex labels this graph is ABOUT.
#:
#: The traversal is label-agnostic — `(start)-[*1..n]-(neighbor)` crosses whatever is
#: wired to the start vertex — so the read came back carrying storage internals as
#: though they were domain objects. Measured on a dev environment: a production's two-hop
#: neighbourhood held 44 nodes, of which 14 were `rep:rep-…` `Representation` vertices
#: reached by a `HAS_REPRESENTATION` edge. They rendered as untitled, untyped circles —
#: there is nothing here to name a rendition with — and that internal edge label sat in
#: the relationship filter beside modelled types like `crewedBy`, in a different naming
#: convention because it is not one of them.
#:
#: A rendition is a fact ABOUT an asset, not something the asset is related to. Lineage
#: and provenance have their own readers that ask for those labels deliberately.
#:
#: Narrowed HERE rather than in the openCypher because constraining the walk needs a
#: predicate over `nodes(path)`, and Neptune's openCypher supports no list predicate
#: but `exists()` (Neptune Analytics answered `UNSUPPORTED_OPERATION: 'all' predicate
#: function is not supported`).
_MODELLED_LABELS = frozenset({"Entity", "entity"}) | _ASSET_LABELS

#: Property keys carrying the domain id, in preference order. ``id`` is what
#: ``traverse_neighbors`` matches on; the others are defensive.
_ID_KEYS = ("id", "entity_id", "entityId", "asset_id", "assetId")

#: Property keys carrying a human title, in preference order.
_TITLE_KEYS = ("name", "title", "label")

#: Property keys carrying the type slug, in preference order.
_TYPE_KEYS = (
    "entity_type_id",
    "entityTypeId",
    "entity_type",
    "entityType",
    "asset_type",
    "assetType",
)

#: Edge property keys carrying the relationship type, in preference order. The
#: Neptune edge ``~type`` is the fallback and arrives as ``GraphEdge.label``.
_REL_TYPE_KEYS = ("relationship_type", "relationshipType")

#: Time-anchored range keys the list rendering reads. Kept on the
#: wire because the design requires ONE shape to feed both renderings, and the visual
#: graph draws these as dashed time-anchored edges.
_START_KEYS = ("start_date", "startDate")
_END_KEYS = ("end_date", "endDate")


@dataclass(frozen=True)
class GraphShapeLimits:
    """Server policy, passed in so the shaping stays free of route constants."""

    max_nodes: int
    edge_page_size: int


def _first(props: dict, keys: tuple[str, ...]) -> str | None:
    """The first non-empty string value among ``keys``, else ``None``."""
    for key in keys:
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _domain_id(node: GraphNode) -> str | None:
    """The node's DOMAIN id, never the Neptune-internal one.

    ``None`` when the vertex carries no domain id — such a node cannot be
    navigated to and cannot have its edges rewritten, so it is not
    representable on this contract and is dropped.
    """
    return _first(node.properties or {}, _ID_KEYS)


def _kind(node: GraphNode) -> str:
    return KIND_ASSET if (node.label or "") in _ASSET_LABELS else KIND_ENTITY


def _is_modelled(node: GraphNode) -> bool:
    """Whether this vertex is part of the graph the reader asked about.

    A vertex with NO label is kept: plain-key Neptune responses and hand-built fixtures
    carry none, and this filter exists to exclude labels it recognises as internal — not
    to require a label it cannot always see. Silence is not evidence of internality.
    """
    label = node.label or ""
    return label == "" or label in _MODELLED_LABELS


def _tombstone(props: dict) -> bool:
    """Whether the vertex is soft-deleted.

    Tombstones are RETAINED rather than filtered, matching the 1.6 section
    reads: a tombstoned endpoint renders as a tombstone, never as a live link
    and never as a silent absence.
    """
    if bool(props.get("tombstone", False)):
        return True
    return (props.get("status") or "") == "deleted"


def _relationship_type(edge: GraphEdge) -> str:
    return _first(edge.properties or {}, _REL_TYPE_KEYS) or (edge.label or "")


def shape_graph(
    result: GraphResult,
    *,
    focus_entity_id: str,
    limits: GraphShapeLimits,
    relationship_types: list[str] | None = None,
) -> dict:
    """The pinned ``data`` payload for ``GET /v1/entities/{id}/graph``.

    Args:
        result: What the gateway returned (already tenant-filtered by the
            openCypher query plus the gateway's defense-in-depth node filter).
        focus_entity_id: The page entity. Never evicted by the cap, and echoed
            so the renderer can size it differently (focus r34 / neighbour r25)
            without a second read.
        limits: Server policy — the node cap and the per-node edge page size.
        relationship_types: The caller's validated allow-list, or empty/None for
            no filter. Applied HERE rather than in the traversal because the
            filter must not change which nodes the cap arithmetic counted.

    Returns:
        ``{focus, nodes, edges, truncation}`` — the ONE shape that feeds both the
        visual graph and the list rendering.
    """
    allow = {slug for slug in (relationship_types or []) if slug}

    # ---- 1. Nodes: domain-id keyed, curated fields, deterministic order ----
    by_domain_id: dict[str, dict] = {}
    internal_to_domain: dict[str, str] = {}
    for node in result.nodes or []:
        props = node.properties or {}
        domain_id = _domain_id(node)
        if domain_id is None:
            # Not representable: no domain id means nothing to navigate to and
            # no way to rewrite an edge endpoint onto it.
            continue
        if not _is_modelled(node):
            # Skipped BEFORE `internal_to_domain`, deliberately. Leaving it out of that
            # map is what drops the edges that reach it: step 2 discards an edge whose
            # endpoint has no domain id, so an internal vertex takes its internal edges
            # with it instead of leaving them dangling.
            continue
        if node.id:
            internal_to_domain[node.id] = domain_id
        # Also map the domain id to itself, so an edge that already references a
        # domain id (a plain-key Neptune response) still resolves.
        internal_to_domain.setdefault(domain_id, domain_id)
        if domain_id in by_domain_id:
            continue
        by_domain_id[domain_id] = {
            "id": domain_id,
            "kind": _kind(node),
            "subtype": _first(props, _TYPE_KEYS),
            "title": _first(props, _TITLE_KEYS),
            "tombstone": _tombstone(props),
            # Filled in step 5. Present from the start so the field is never
            # absent on a node — an absent count reads as "none undisplayed",
            # which is a claim, not a gap.
            "undisplayedEdgeCount": 0,
        }

    total_nodes = len(by_domain_id)

    # ---- 2. Edges: rewrite endpoints, filter by type, drop unresolvable ----
    shaped_edges: dict[str, dict] = {}
    for edge in result.edges or []:
        rel_type = _relationship_type(edge)
        if allow and rel_type not in allow:
            continue
        source = internal_to_domain.get(edge.source)
        target = internal_to_domain.get(edge.target)
        # An endpoint with no domain id is not representable, so neither is the
        # edge — this is also what prunes the gateway's dangling edges, since a
        # tenant-filtered node never entered ``internal_to_domain``.
        if source is None or target is None:
            continue
        if source not in by_domain_id or target not in by_domain_id:
            continue
        edge_id = edge.id or f"{source}:{rel_type}:{target}"
        if edge_id in shaped_edges:
            continue
        props = edge.properties or {}
        shaped_edges[edge_id] = {
            "id": edge_id,
            "source": source,
            "target": target,
            "relationshipType": rel_type,
            "startDate": _first(props, _START_KEYS),
            "endDate": _first(props, _END_KEYS),
        }

    # Total incident edges per node, BEFORE paging — the denominator every
    # ``undisplayedEdgeCount`` is measured against.
    incident: dict[str, list[str]] = {domain_id: [] for domain_id in by_domain_id}
    for edge_id in sorted(shaped_edges):
        shaped = shaped_edges[edge_id]
        incident[shaped["source"]].append(edge_id)
        if shaped["target"] != shaped["source"]:
            incident[shaped["target"]].append(edge_id)

    # ---- 3. Reachability walk: the cap and the edge page, together ----
    #
    # A node enters the response only WITH the edge that reached it. That is
    # what makes the modal's footer arithmetic true ("new nodes <= edges", Story
    # 2.2): loading a node's next edge page brings at most one page of edges and
    # at most that many new nodes. The rejected alternative — page each node
    # independently and union the results — let a hub report 15 undisplayed
    # edges while all 40 were on the wire, because each leaf contributed the
    # very edge the hub had withheld.
    #
    # The invariant this maintains, and the one the contract states: NO node in
    # the response has more than ``edge_page_size`` incident edges present, and
    # every node reports how many of its own were withheld.
    included: set[str] = set()
    present_incident: dict[str, int] = dict.fromkeys(by_domain_id, 0)
    visited: list[str] = []
    seen: set[str] = set()

    if focus_entity_id in by_domain_id:
        visited.append(focus_entity_id)
        seen.add(focus_entity_id)

    cursor = 0
    while cursor < len(visited):
        current = visited[cursor]
        cursor += 1
        for edge_id in incident[current]:
            if present_incident[current] >= limits.edge_page_size:
                # This node's page is full; the remainder is reported, not shipped.
                break
            if edge_id in included:
                continue
            shaped = shaped_edges[edge_id]
            other = shaped["target"] if shaped["source"] == current else shaped["source"]
            if present_incident[other] >= limits.edge_page_size:
                # The far end is already at its page; taking this edge would
                # break the invariant on that node instead of this one.
                continue
            if other not in seen and len(seen) >= limits.max_nodes:
                # The node cap binds. The edge is withheld rather than shipped
                # dangling, and shows up in `current`'s undisplayed count.
                continue
            included.add(edge_id)
            present_incident[current] += 1
            if other != current:
                present_incident[other] += 1
            if other not in seen:
                seen.add(other)
                visited.append(other)

    by_domain_id = {
        domain_id: shaped for domain_id, shaped in by_domain_id.items() if domain_id in seen
    }
    for domain_id, shaped in by_domain_id.items():
        # Measured against what is ACTUALLY on the wire, so the count can never
        # contradict the payload it travels in.
        # A paged read reports a node's true degree; the edges it shipped would
        # under-count what a hub withholds.
        degree = max(len(incident[domain_id]), int((result.degrees or {}).get(domain_id, 0)))
        shaped["undisplayedEdgeCount"] = max(0, degree - present_incident[domain_id])

    edges = [shaped_edges[edge_id] for edge_id in sorted(included)]
    truncated = len(by_domain_id) < total_nodes

    focus = by_domain_id.get(focus_entity_id)
    return {
        "focus": {
            "entityId": focus_entity_id,
            "subtype": (focus or {}).get("subtype"),
            "title": (focus or {}).get("title"),
            # Honest about the case the traversal returned nothing for the
            # focus: the modal's empty-neighborhood state, not a fabricated node.
            "present": focus is not None,
        },
        "nodes": [by_domain_id[domain_id] for domain_id in sorted(by_domain_id)],
        "edges": edges,
        "truncation": {
            "nodes": {
                "loaded": len(by_domain_id),
                "total": total_nodes,
                "cap": limits.max_nodes,
                "truncated": truncated,
            },
            "edgePageSize": limits.edge_page_size,
        },
    }
