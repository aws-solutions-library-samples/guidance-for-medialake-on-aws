"""GET /entities/<entity_id>/graph — the entity's neighborhood.

Returns the neighborhood as the PINNED graph wire contract
(`contracts/entity-graph/graph.schema.json`), bounded by server policy and safe
to hand straight to the Graph Modal and its accessible list
rendering with no second read.

## What is server policy and what is presentation

The graph design splits these, and the split is why this route accepts the parameters it
accepts:

* **Server policy, not negotiable by a client** — the node cap
  (``MAX_GRAPH_NODES``), the per-node edge page (``EDGE_PAGE_SIZE``) and the
  depth ceiling (``MAX_DEPTH``). There is no parameter to raise or lower any of
  them. A client that asks for depth 9 gets a 400, not a silently clamped 5.
* **Presentation constraints the modal enforces** — the view's
  ``relationshipTypeAllowList`` and its depth subset. Those arrive as ORDINARY
  VALIDATED PARAMETERS (``relationshipTypes``, ``depth``). **This route never
  reads a View Definition**, which is what keeps the graph read usable by
  anything that is not the modal, and keeps an allow-list from being mistaken
  for access control.

## Permission filtering

Filtering is at TENANT granularity, which is the platform's actual position
today — see `contracts/entity-context-summary/README.md` rule 3: *"the caller's
``entities:read`` spans the tenant; no per-entity ACLs exist"*. It is applied in
three places that agree by construction: the gateway's per-hop openCypher
puts ``tenantId`` on every frontier vertex and every neighbour, the gateway
re-filters nodes defensively, and the shaping layer drops any edge whose
endpoints did not survive. So the graph and the list/section reads filter
identically, and a node that does not survive leaks neither its existence nor
its title — the shaped payload has no property passthrough to leak through.

Route permission is edge-only (``entities:read`` in the authorizer's
``ROUTE_PERMISSIONS``), consistent with the rest of the entities API.
"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.graph_contract import GraphShapeLimits, shape_graph
from handler import app, logger, tracer
from infra.graph_gateway import EntityAnalyticsGateway
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from routes.graph_common import (
    EDGE_PAGE_SIZE,
    MAX_GRAPH_NODES,
    parse_depth,
    parse_relationship_types,
    validate_relationship_types,
)

from shared_utilities import get_current_context, json_response

_gateway = EntityAnalyticsGateway()
_repository = EntityRepository()


def _published_relationship_types(tenant_id: str) -> set[str]:
    """Active relationship-type ids from BOTH ``RELTYPE#`` partitions.

    The ``context_summary._hierarchy_types`` set-membership pattern: ONE merged
    read serving N membership checks, rather than one
    ``resolve_relationship_type`` call per requested id.
    """
    rows = _repository.list_relationship_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_relationship_types(tenant_id)
    return {
        row["relationship_type_id"]
        for row in rows
        if row.get("relationship_type_id") and (row.get("status") or "active") == "active"
    }


@app.get("/entities/<entity_id>/graph")
@tracer.capture_method
def get_entity_graph(entity_id: str):
    """Return the entity's bounded, shaped neighborhood.

    Query parameters:
        depth: Hop distance 1-5 (default 3). ``hops`` is accepted as the legacy
            spelling; ``depth`` wins when both are present.
        relationshipTypes: Optional comma-separated allow-list, validated
            against the merged relationship-type registry.

    Raises:
        BadRequestError: 400 on a malformed/out-of-range ``depth``, a
            present-but-empty or over-long ``relationshipTypes``, or an unknown
            relationship type (validation-first — the gateway is not called).
        NotFoundError: 404 when the entity does not exist for the caller's
            tenant OR is soft-deleted (the ``context_summary`` precedent —
            deleted pages don't open).
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    # Typed-400 validation FIRST, before any IO.
    depth = parse_depth(params)
    requested_types = parse_relationship_types(params)

    item = _repository.get(ctx.tenant_id, entity_id)
    if item is None or item.get("status") == "deleted":
        raise NotFoundError(f"Entity '{entity_id}' not found")

    if requested_types:
        validate_relationship_types(requested_types, _published_relationship_types(ctx.tenant_id))

    result = _gateway.get_entity_graph(
        entity_id=entity_id,
        tenant_id=ctx.tenant_id,
        hops=depth,
        edge_page_size=EDGE_PAGE_SIZE,
        max_nodes=MAX_GRAPH_NODES,
        relationship_types=requested_types or None,
    )

    payload = shape_graph(
        result,
        focus_entity_id=entity_id,
        limits=GraphShapeLimits(max_nodes=MAX_GRAPH_NODES, edge_page_size=EDGE_PAGE_SIZE),
        relationship_types=requested_types,
    )

    nodes = payload["truncation"]["nodes"]
    logger.info(
        "Entity graph read",
        extra={
            "entity_id": entity_id,
            "depth": depth,
            "relationship_types": requested_types,
            "nodes_loaded": nodes["loaded"],
            "nodes_total": nodes["total"],
            "truncated": nodes["truncated"],
            "edges": len(payload["edges"]),
        },
    )

    # Per-principal payload (tenant-filtered nodes, caller-scoped): private
    # caching only, matching context_summary and the 1.6 section reads.
    response = json_response(data=payload)
    response.headers["Cache-Control"] = "private"
    return response
