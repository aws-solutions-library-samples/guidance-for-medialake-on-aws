"""Neptune graph read adapter for the Entity service.

Provides graph traversal, related entity discovery, shortest path and
structural matching backed by the Neptune graph. Semantic (vector) entity
search lives in ``infra.entity_vector_gateway`` (OpenSearch k-NN).
All methods enforce tenant_id isolation and return domain model types.
"""

import asyncio
import time

from aws_lambda_powertools import Logger
from domain.graph_models import (
    EntityNode,
    GraphEdge,
    GraphNode,
    GraphResult,
    MatchScore,
)
from neptune_client import (
    NeptuneClient,
    NeptuneClientError,
    TenantIsolationError,
    is_valid_edge_label,
    multivalue_token,
    quote_edge_label,
    traverse_neighbors,
)
from neptune_client.queries import _escape

logger = Logger(child=True)

_MAX_HOPS = 5

#: Defaults for :meth:`EntityAnalyticsGateway.get_entity_graph`. The route passes its
#: own server policy (``routes.graph_common``); these match it.
_DEFAULT_EDGE_PAGE = 25
_DEFAULT_MAX_NODES = 500

#: Seconds one hop of :meth:`EntityAnalyticsGateway.get_entity_graph` may wait for
#: Neptune's response, per attempt. A hop is one bounded query (warm reads of a
#: 1,750-link entity's depth-2 neighbourhood take 1.4-2.5 s in total), but the client's
#: default read timeout is 30 s, longer than API Gateway's 29 s: on a test deployment one hop's
#: read hung, its retry answered in 4 s, and the request had already returned 504.
#: Eight seconds lets a hung hop be retried inside the gateway's limit.
_HOP_READ_TIMEOUT_SECONDS = 8.0

#: Longest path :meth:`EntityAnalyticsGateway.run_shortest_path` searches for. Each
#: extra hop is another bounded probe, and a variable-length match grows fast with
#: depth on a dense graph.
_MAX_SHORTEST_PATH_HOPS = 6

#: Wall-clock budget for one :meth:`EntityAnalyticsGateway.run_shortest_path` call,
#: checked before each deeper probe. An unreachable pair otherwise runs every probe
#: back to back, each allowed the server's full query timeout. Five seconds leaves
#: room for the probe already in flight inside the 35-second API Lambda timeout.
_SHORTEST_PATH_BUDGET_SECONDS = 5.0


#: The clock the budget is measured on; module-level so tests can replace it without
#: also replacing the event loop's clock.
_clock = time.monotonic


class ShortestPathBudgetExceededError(TimeoutError):
    """The search ran out of time before proving a path exists or not.

    Distinct from an empty result: ``[]`` means no path of at most
    :data:`_MAX_SHORTEST_PATH_HOPS` hops exists; this means the search stopped early.
    """


def _cypher_string(value: str) -> str:
    """Quote a value as an openCypher string literal, escaping the terminators."""
    escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _shared_external_ids_expression(external_ids: list[str]) -> str:
    """openCypher expression counting how many of ``external_ids`` a candidate carries.

    The vertex property is a **framed delimited scalar**, not a list, because
    Neptune stores scalar property values only. The count is therefore a sum of framed
    ``CONTAINS`` tests built from the values the caller already holds, which also
    avoids depending on ``split()``.

    This replaces ``size([x IN e.external_ids WHERE x IN c.external_ids])``. That
    form could never match: a list-valued property is rejected at write time, so
    ``external_ids`` was always absent from every vertex and the term contributed
    nothing to the score while looking like it did.

    Returns the literal ``"0"`` when the entity has no external ids, keeping the
    surrounding projection shape identical.
    """
    tokens = [multivalue_token(x) for x in external_ids if x]
    if not tokens:
        return "0"
    terms = [
        f"CASE WHEN c.external_ids CONTAINS {_cypher_string(token)} THEN 1 ELSE 0 END"
        for token in tokens
    ]
    return "(" + " + ".join(terms) + ")"


def _get_client() -> NeptuneClient:
    """Build a Neptune client from NEPTUNE_ENDPOINT / NEPTUNE_PORT."""
    return NeptuneClient.from_env()


def _run_client_op(operation):
    """Run one client operation and close the client in a SINGLE event loop.

    ``operation`` is an ``async`` callable that receives the live
    :class:`NeptuneClient` and returns the operation's result.

    ## Why this exists — the 502 this fixes

    Every gateway method used to drive the async client with a PAIR of
    ``asyncio.run`` calls: one for the query and a second, in ``finally``, for
    ``client.close()``::

        try:
            result = asyncio.run(client.execute_query(...))
        finally:
            asyncio.run(client.close())

    ``asyncio.run`` creates a fresh event loop and CLOSES it on return. The
    client's :class:`httpx.AsyncClient` (``http2=True``) is created lazily on
    first use, so its connection pool binds to the FIRST loop. That loop is
    already closed by the time the ``finally`` opens a SECOND loop to call
    ``aclose()``, so ``aclose()`` tears down transport bound to a closed loop
    and raises ``RuntimeError: Event loop is closed``. Raised from ``finally``,
    it masks any real result, propagates unhandled out of the Lambda handler,
    and API Gateway surfaces it as **502 Bad Gateway** — on every graph call,
    including the depth-2 neighborhood read behind the Graph Modal.

    The unit suite never caught it because ``_get_client`` is mocked with an
    ``AsyncMock`` whose ``close`` holds no loop-bound resource.

    Running the operation and the close inside ONE ``asyncio.run`` keeps the
    client's creation and teardown on the same loop, so ``aclose()`` always
    runs against a live loop.
    """

    async def _driver():
        client = _get_client()
        try:
            return await operation(client)
        finally:
            await client.close()

    return asyncio.run(_driver())


def _validate_tenant_id(tenant_id: str) -> None:
    """Validate tenant_id is present and non-empty.

    Raises:
        TenantIsolationError: If tenant_id is None or empty.
    """
    if not tenant_id:
        raise TenantIsolationError()


class EntityAnalyticsGateway:
    """Neptune graph read adapter for the Entity service.

    Provides graph traversal, shortest path and identity-resolution
    structural matching backed by the Neptune graph. All methods enforce
    tenant_id isolation and return typed domain models.
    """

    def get_entity_graph(
        self,
        entity_id: str,
        tenant_id: str,
        hops: int = 3,
        *,
        edge_page_size: int = _DEFAULT_EDGE_PAGE,
        max_nodes: int = _DEFAULT_MAX_NODES,
        relationship_types: list[str] | None = None,
    ) -> GraphResult:
        """Walk an entity's neighbourhood one hop at a time, a page of edges per node.

        Each hop is ONE query over the whole frontier. It returns, per frontier node, its
        true incident-edge count and its first ``edge_page_size`` edges (by edge id) to
        entity and asset neighbours. Neighbours not yet seen form the next frontier,
        until ``hops`` hops or ``max_nodes`` nodes. So a read costs at most
        ``hops`` queries and ``max_nodes × edge_page_size`` edges, however linked the
        neighbours are.

        This replaced a variable-length path match (``(start)-[*1..n]-(neighbor)``) that
        returned every path with its full nodes and edges. On a test deployment a depth-2 read of an
        interview whose organisation had 197 links returned 15,576 paths (93 MB) and timed
        out at the API (29 s), while the response could only ever carry 500 nodes and 25
        edges per node. It also crossed internal vertices (node runs, prompts, model
        invocations) that the response then dropped.

        Args:
            entity_id: The entity to start from (its domain id).
            tenant_id: Tenant identifier for isolation. Required.
            hops: Hops to walk, 1 to 5.
            edge_page_size: Edges fetched per expanded node.
            max_nodes: Nodes the walk admits for expansion, the focus included.
            relationship_types: Only follow edges of these types, when given.

        Returns:
            GraphResult with the nodes and edges found, and ``degrees`` (the true incident
            count) for each node it expanded. Empty when the entity has no neighbours or
            does not exist.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
            ValueError: If hops is outside 1-5 or a bound is not positive.
        """
        _validate_tenant_id(tenant_id)

        if hops > _MAX_HOPS:
            raise ValueError(f"hops must not exceed {_MAX_HOPS}, got {hops}")
        if hops < 1:
            raise ValueError(f"hops must be at least 1, got {hops}")
        if edge_page_size < 1 or max_nodes < 1:
            raise ValueError("edge_page_size and max_nodes must be positive")

        types = sorted({t for t in (relationship_types or []) if t})
        query = _neighbour_page_query(edge_page_size, typed=bool(types))

        async def _walk(client) -> GraphResult:
            nodes: dict[str, GraphNode] = {}
            edges: dict[str, GraphEdge] = {}
            degrees: dict[str, int] = {}
            seen = {entity_id}
            frontier = [entity_id]
            for hop in range(1, hops + 1):
                if not frontier:
                    break
                params: dict = {"ids": frontier, "tenant": tenant_id}
                if types:
                    params["types"] = types
                started = _clock()
                result = await client.execute_query(
                    query,
                    params,
                    tenant_id=tenant_id,
                    read_timeout=_HOP_READ_TIMEOUT_SECONDS,
                )
                rows = (result or {}).get("results") or []
                frontier = _absorb_hop(
                    rows, tenant_id, nodes, edges, degrees, seen, max_nodes=max_nodes
                )
                logger.debug(
                    "Entity graph hop",
                    extra={
                        "hop": hop,
                        "rows": len(rows),
                        "next_frontier": len(frontier),
                        "ms": int((_clock() - started) * 1000),
                    },
                )
            return GraphResult(
                nodes=list(nodes.values()), edges=list(edges.values()), degrees=degrees
            )

        try:
            return _run_client_op(_walk)
        except NeptuneClientError as e:
            # 404 or empty result means entity not found — return empty
            if e.status_code == 404:
                return GraphResult()
            raise

    def get_asset_graph(self, asset_id: str, tenant_id: str, depth: int = 1) -> GraphResult:
        """Asset-rooted neighborhood for the ⊞ relationship graph modal (3.4).

        ``traverse_neighbors`` is vertex-generic (``MATCH (start {id, tenantId})``)
        so the ONE graph serves asset↔asset (REFERENCES family), asset↔entity
        (typed links), and HAS_SEGMENT edges without cross-service composition.
        A missing vertex (asset never projected / no edges) returns an empty
        result — the modal's empty state, never a 500.

        Args:
            asset_id: The asset vertex id to start traversal from.
            tenant_id: Tenant identifier for isolation. Required.
            depth: Hop distance (route bounds this to 1-2).

        Returns:
            GraphResult with typed nodes and labeled edges.
        """
        _validate_tenant_id(tenant_id)

        query = traverse_neighbors(asset_id, depth, tenant_id)

        try:
            result = _run_client_op(lambda client: client.execute_query(query, tenant_id=tenant_id))
        except NeptuneClientError as e:
            if e.status_code == 404:
                return GraphResult()
            raise

        return _parse_graph_result(result, tenant_id)

    def find_related_entities(
        self,
        entity_id: str,
        tenant_id: str,
        relationship_type: str | None = None,
    ) -> list[EntityNode]:
        """Find entities directly related to the given entity.

        Returns entities connected by one hop, optionally filtered by
        relationship type.

        Args:
            entity_id: The entity vertex id to find relations for.
            tenant_id: Tenant identifier for isolation. Required.
            relationship_type: Optional edge label to filter by
                (e.g., "RELATED_TO", "ABOUT").

        Returns:
            List of EntityNode objects for related entities.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
        """
        _validate_tenant_id(tenant_id)

        # Build query for direct neighbors with optional relationship filter.
        #
        # VALIDATED then QUOTED, where it used to be interpolated raw. Two reasons, and
        # the first is why this read returned nothing for most of the vocabulary: a
        # relationship-type id is normally kebab-case (`has-participant`), and
        # `[r:has-participant]` is an openCypher parse error. The second is that a raw
        # caller string in a query pattern is an injection seam — the label is the one
        # position `_escape` cannot cover, because it is an identifier and not a literal.
        if relationship_type and not is_valid_edge_label(relationship_type):
            raise ValueError(f"invalid relationship type filter: {relationship_type!r}")
        rel_filter = f":{quote_edge_label(relationship_type)}" if relationship_type else ""
        query = (
            f"MATCH (e:Entity {{id: '{entity_id}', tenantId: '{tenant_id}'}})"
            f"-[r{rel_filter}]-(neighbor)\n"
            f"WHERE neighbor.tenantId = '{tenant_id}'\n"
            f"RETURN neighbor"
        )

        try:
            result = _run_client_op(lambda client: client.execute_query(query, tenant_id=tenant_id))
        except NeptuneClientError as e:
            if e.status_code == 404:
                return []
            raise

        return _parse_entity_nodes(result)

    def structural_match(
        self,
        entity_id: str,
        candidate_ids: list[str],
        tenant_id: str,
        external_ids: list[str] | None = None,
    ) -> list[MatchScore]:
        """Compute structural similarity between an entity and candidates.

        Evaluates shared external IDs, shared edges, and graph proximity
        between the given entity and each candidate for identity resolution.

        Args:
            entity_id: The new entity to compare.
            candidate_ids: List of candidate entity IDs to compare against.
            tenant_id: Tenant identifier for isolation. Required.
            external_ids: The new entity's ``"source:value"`` external ids. Passed
                in rather than read back off the ``e`` vertex because the property
                is a framed delimited scalar (Neptune stores no lists), so the
                shared count is built from these values — see
                :func:`_shared_external_ids_expression`. Omitted means "score
                without the external-id term".

        Returns:
            List of MatchScore objects with similarity scores per candidate.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
        """
        _validate_tenant_id(tenant_id)

        if not candidate_ids:
            return []

        # Build a query that computes structural similarity for each candidate.
        # Every interpolated value goes through `_escape`: ids reach this method
        # from events and search hits, and a quote in one used to break (or
        # rewrite) the query.
        tenant = _escape(tenant_id)
        candidates_literal = ", ".join(_escape(cid) for cid in candidate_ids)
        query = (
            f"MATCH (e:Entity {{id: {_escape(entity_id)}, tenantId: {tenant}}})\n"
            f"MATCH (c:Entity {{tenantId: {tenant}}})\n"
            f"WHERE c.id IN [{candidates_literal}]\n"
            # NOTE: ASCII '<-' — a unicode left arrow (U+2190) here made Neptune
            # reject every structural-match call with MALFORMED_QUERY, so Pass 2
            # always raised and identity resolution never scored a candidate.
            f"OPTIONAL MATCH (e)-[r1]-(shared)<-[r2]-(c)\n"
            f"WHERE shared.tenantId = {tenant}\n"
            f"WITH e, c,\n"
            f"  {_shared_external_ids_expression(external_ids or [])} AS shared_ext_ids,\n"
            f"  count(DISTINCT shared) AS shared_edges\n"
            # Graph proximity = 1 / (shortest hop count within 3). Neptune Database
            # has no shortestPath(), so take the minimum length over the bounded
            # variable-length matches instead; `min` over no rows is null, which
            # scores 0 exactly as "no path" did.
            f"OPTIONAL MATCH path = (e)-[*1..3]-(c)\n"
            f"WITH c, shared_ext_ids, shared_edges, min(length(path)) AS hops\n"
            f"WITH c, shared_ext_ids, shared_edges,\n"
            f"  CASE WHEN hops IS NULL THEN 0.0 ELSE 1.0 / hops END AS proximity\n"
            f"RETURN c.id AS candidate_id,\n"
            f"  shared_ext_ids,\n"
            f"  shared_edges,\n"
            f"  proximity,\n"
            f"  (shared_ext_ids * 0.4 + shared_edges * 0.3 + proximity * 0.3) AS combined_score\n"
            f"ORDER BY combined_score DESC"
        )

        result = _run_client_op(lambda client: client.execute_query(query, tenant_id=tenant_id))

        return _parse_match_scores(result)

    def run_shortest_path(self, from_id: str, to_id: str, tenant_id: str) -> list[GraphNode]:
        """Find the shortest path between two entities in the tenant's subgraph.

        Neptune Database's openCypher has no ``shortestPath()`` and no algorithm
        library, so the path is found by iterative deepening: one fixed-length
        match per length, ``1..``:data:`_MAX_SHORTEST_PATH_HOPS`, stopping at the
        first length that connects the two entities. The first hit is therefore a
        minimum-hop path. Every vertex on the path must belong to the tenant; the
        predicate is applied to each intermediate vertex during matching (see
        :func:`_shortest_path_probe`), and each probe stops at ``LIMIT 1``.

        Args:
            from_id: Source entity identifier.
            to_id: Target entity identifier.
            tenant_id: Tenant identifier for isolation. Required.

        Returns:
            Ordered list of GraphNode from ``from_id`` to ``to_id``. Empty if no
            path of at most :data:`_MAX_SHORTEST_PATH_HOPS` hops exists.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
            ShortestPathBudgetExceededError: The probes used up
                :data:`_SHORTEST_PATH_BUDGET_SECONDS` before finding a path or
                exhausting the hop limit.
        """
        _validate_tenant_id(tenant_id)
        if not from_id or not to_id:
            raise ValueError("from_id and to_id are required")
        if from_id == to_id:
            return []

        async def _deepen(client) -> list[GraphNode]:
            # Every probe on ONE client inside ONE event loop (see _run_client_op).
            deadline = _clock() + _SHORTEST_PATH_BUDGET_SECONDS
            for hops in range(1, _MAX_SHORTEST_PATH_HOPS + 1):
                if hops > 1 and _clock() >= deadline:
                    raise ShortestPathBudgetExceededError(
                        f"shortest path search stopped after {hops - 1} hop(s): "
                        f"{_SHORTEST_PATH_BUDGET_SECONDS}s budget used"
                    )
                query = _shortest_path_probe(from_id, to_id, tenant_id, hops)
                result = await client.execute_query(query, tenant_id=tenant_id)
                path = _parse_path_nodes(result, tenant_id)
                if path:
                    return path
            return []

        return _run_client_op(_deepen)


def _shortest_path_probe(from_id: str, to_id: str, tenant_id: str, hops: int) -> str:
    """openCypher returning one path of exactly ``hops`` hops, every vertex in-tenant.

    The pattern is spelled out hop by hop, ``(a)-[]-(n1 {tenantId: t})-[]-...-(b)``,
    so the tenant predicate on every intermediate vertex is applied WHILE matching
    and an out-of-tenant vertex prunes the walk there. A variable-length
    ``[*k..k]`` pattern cannot carry a node predicate, and checking ``nodes(p)``
    afterwards needs an aggregation that consumes every path before ``LIMIT 1``
    can stop it. With no aggregation here, ``LIMIT 1`` ends the probe at the first
    in-tenant path.

    Probing lengths 1, 2, 3... in order keeps the first hit a minimum-hop path.
    """
    if hops < 1:
        raise ValueError(f"hops must be at least 1, got {hops}")
    tenant = _escape(tenant_id)
    middle = "".join(f"-[]-(n{i} {{tenantId: {tenant}}})" for i in range(1, hops))
    return (
        f"MATCH (a {{id: {_escape(from_id)}, tenantId: {tenant}}}),"
        f" (b {{id: {_escape(to_id)}, tenantId: {tenant}}})\n"
        f"MATCH p = (a){middle}-[]-(b)\n"
        f"RETURN nodes(p) AS path\n"
        f"LIMIT 1"
    )


# ---------------------------------------------------------------------------
# Raw Neptune element accessors
#
# The Neptune ``/openCypher`` JSON response represents raw graph
# elements (returned by ``nodes(path)`` / ``relationships(path)`` and bare
# ``RETURN n`` projections) with tilde-prefixed keys:
#
#   node:         {"~id", "~entityType": "node",         "~labels": [...], "~properties": {...}}
#   relationship: {"~id", "~entityType": "relationship", "~start", "~end", "~type", "~properties": {...}}
#
# These accessors read the real ``~`` keys first and fall back to the plain
# keys (``id`` / ``label`` / ``properties`` / ``source`` / ``target``) so that
# explicitly column-projected results and test fixtures keep working.
# ---------------------------------------------------------------------------


def _neighbour_page_query(edge_page_size: int, *, typed: bool) -> str:
    """One hop of the entity graph walk: per frontier node, its degree and a page of edges.

    Only entity and asset neighbours of the same tenant count; the other vertices wired
    to an entity (node runs, prompts, model versions, representations) are lineage and
    storage internals that the graph read never shows. Edges are paged by edge id, so the
    same request returns the same page. The page size is an integer the caller controls,
    inlined because Neptune allows no parameter in a list slice bound.
    """
    if not isinstance(edge_page_size, int) or edge_page_size < 1:
        raise ValueError("edge_page_size must be a positive integer")
    type_filter = " AND (type(r) IN $types OR r.relationship_type IN $types)" if typed else ""
    # `f.id IN $ids`, not `UNWIND $ids AS fid MATCH (f {id: fid, ...})`: measured on
    # the test deployment's Neptune, the UNWIND form took 2.8 s for six frontier ids where this takes
    # 60 ms, because it does not reach the id index once per row.
    return (
        "MATCH (f) WHERE f.id IN $ids AND f.tenantId = $tenant\n"
        "MATCH (f)-[r]-(n)\n"
        f"WHERE n.tenantId = $tenant AND (n:Entity OR n:Asset){type_filter}\n"
        "WITH f, r, n ORDER BY id(r)\n"
        "WITH f, count(r) AS degree, collect({rid: id(r), type: type(r), rp: properties(r), "
        "src: startNode(r).id, dst: endNode(r).id, nl: labels(n), np: properties(n)}) AS hits\n"
        "RETURN f.id AS fid, labels(f) AS fl, properties(f) AS fp, degree, "
        f"hits[0..{edge_page_size}] AS page"
    )


def _first_label(labels) -> str:
    if isinstance(labels, list):
        return str(labels[0]) if labels else ""
    return str(labels or "")


def _absorb_hop(
    rows: list[dict],
    tenant_id: str,
    nodes: dict[str, GraphNode],
    edges: dict[str, GraphEdge],
    degrees: dict[str, int],
    seen: set[str],
    *,
    max_nodes: int,
) -> list[str]:
    """Add one hop's rows to the walk; return the next frontier.

    Every node a page names is kept, so the response can count what the cap withholds;
    only the first ``max_nodes`` nodes are expanded. Rows are taken in id order so the
    nodes the cap admits do not depend on the order Neptune answered in.
    """
    frontier: list[str] = []
    for row in sorted(rows, key=lambda r: str(r.get("fid") or "")):
        fid = row.get("fid")
        props = row.get("fp") or {}
        # Defense in depth: the query filters on the tenant already.
        if not fid or props.get("tenantId", tenant_id) != tenant_id:
            continue
        nodes.setdefault(
            fid, GraphNode(id=fid, label=_first_label(row.get("fl")), properties=props)
        )
        degrees[fid] = int(row.get("degree") or 0)
        for hit in row.get("page") or []:
            other = hit.get("np") or {}
            other_id = other.get("id")
            if not other_id or other.get("tenantId", tenant_id) != tenant_id:
                continue
            nodes.setdefault(
                other_id,
                GraphNode(id=other_id, label=_first_label(hit.get("nl")), properties=other),
            )
            edge_id = hit.get("rid")
            if edge_id and edge_id not in edges:
                edges[edge_id] = GraphEdge(
                    id=edge_id,
                    source=hit.get("src") or "",
                    target=hit.get("dst") or "",
                    label=hit.get("type") or "",
                    properties=hit.get("rp") or {},
                )
            if other_id not in seen and len(seen) < max_nodes:
                seen.add(other_id)
                frontier.append(other_id)
    return frontier


def _element_properties(element: dict) -> dict:
    """Return an element's property map (``~properties`` with plain fallback)."""
    props = element.get("~properties")
    if props is None:
        props = element.get("properties")
    return props if isinstance(props, dict) else {}


def _element_id(element: dict) -> str:
    """Return an element's identifier (Neptune ``~id`` with plain fallback).

    For vertices this is the Neptune-internal vertex id, which is what edges
    reference via ``~start`` / ``~end`` — so it is preserved as the node id to
    keep the node/edge graph referentially consistent. The domain entity id is
    carried in the node's ``properties`` (``properties["id"]``).
    """
    return element.get("~id") or element.get("id") or ""


def _node_label(node: dict) -> str:
    """Return a single vertex label.

    Neptune returns ``~labels`` as a list; take the first. Falls back to a
    plural/singular plain key for column-projected results and test fixtures.
    """
    labels = node.get("~labels")
    if labels is None:
        labels = node.get("labels")
    if isinstance(labels, list):
        return labels[0] if labels else ""
    if isinstance(labels, str) and labels:
        return labels
    return node.get("~label") or node.get("label") or ""


def _parse_graph_result(result: dict, tenant_id: str) -> GraphResult:
    """Parse a Neptune openCypher response into a GraphResult.

    Filters all nodes to ensure tenant_id matches (defense in depth).
    Returns empty GraphResult if no results found.
    """
    if not result or "results" not in result:
        return GraphResult()

    nodes: dict[str, GraphNode] = {}
    edges: dict[str, GraphEdge] = {}

    for record in result.get("results", []):
        # Parse nodes from the path
        for node_data in record.get("nodes", []):
            node_props = _element_properties(node_data)
            node_id = _element_id(node_data)
            node_tenant = node_props.get("tenantId") or node_data.get("tenantId", "")
            # Defense in depth: only include nodes matching tenant_id
            if node_tenant and node_tenant != tenant_id:
                continue
            if node_id and node_id not in nodes:
                nodes[node_id] = GraphNode(
                    id=node_id,
                    label=_node_label(node_data),
                    properties=node_props,
                )

        # Parse edges from the path
        for edge_data in record.get("edges", []):
            edge_id = _element_id(edge_data)
            if edge_id and edge_id not in edges:
                edges[edge_id] = GraphEdge(
                    id=edge_id,
                    source=edge_data.get("~start") or edge_data.get("source", ""),
                    target=edge_data.get("~end") or edge_data.get("target", ""),
                    label=edge_data.get("~type") or edge_data.get("label", ""),
                    properties=_element_properties(edge_data),
                )

    return GraphResult(nodes=list(nodes.values()), edges=list(edges.values()))


def _parse_entity_nodes(result: dict) -> list[EntityNode]:
    """Parse a Neptune openCypher response into a list of EntityNode."""
    if not result or "results" not in result:
        return []

    entities: list[EntityNode] = []
    for record in result.get("results", []):
        neighbor = record.get("neighbor", {})
        # Prefer the raw Neptune ``~properties`` map; fall back to a plain
        # ``properties`` key, then to the neighbor dict itself.
        props = neighbor.get("~properties")
        if props is None:
            props = neighbor.get("properties", neighbor)
        if not isinstance(props, dict):
            props = {}
        entities.append(
            EntityNode(
                id=props.get("id", ""),
                name=props.get("name", ""),
                entity_type=props.get("entity_type", ""),
                properties=props,
            )
        )

    return entities


def _parse_match_scores(result: dict) -> list[MatchScore]:
    """Parse structural match query results into a list of MatchScore."""
    if not result or "results" not in result:
        return []

    scores: list[MatchScore] = []
    for record in result.get("results", []):
        scores.append(
            MatchScore(
                candidate_id=record.get("candidate_id", ""),
                combined_score=float(record.get("combined_score", 0.0)),
                shared_external_ids=int(record.get("shared_ext_ids", 0)),
                shared_edges=int(record.get("shared_edges", 0)),
                graph_proximity=float(record.get("proximity", 0.0)),
            )
        )

    return scores


def _parse_path_nodes(result: dict, tenant_id: str) -> list[GraphNode]:
    """Parse shortest path results into an ordered list of GraphNode.

    :meth:`EntityAnalyticsGateway.run_shortest_path` returns ``nodes(p)`` as a
    single ``path`` list. Defense in depth: only nodes matching ``tenant_id`` are
    returned.
    """
    if not result or "results" not in result:
        return []

    records = result.get("results", [])
    if not records:
        return []

    # Path may be returned as a list of nodes on the first record, or as
    # one node per record in path order. Handle both shapes.
    first = records[0]
    raw_nodes: list[dict]
    if isinstance(first.get("path"), list):
        raw_nodes = first["path"]
    elif isinstance(first.get("nodes"), list):
        raw_nodes = first["nodes"]
    else:
        raw_nodes = [record.get("node", record) for record in records if record]

    path: list[GraphNode] = []
    for node_data in raw_nodes:
        if not isinstance(node_data, dict):
            continue
        node_props = _element_properties(node_data)
        node_id = _element_id(node_data)
        node_tenant = node_props.get("tenantId") or node_data.get("tenantId", "")
        # Defense in depth: only include nodes matching tenant_id
        if node_tenant and node_tenant != tenant_id:
            continue
        path.append(
            GraphNode(
                id=node_id,
                label=_node_label(node_data),
                properties=node_props,
            )
        )

    return path
