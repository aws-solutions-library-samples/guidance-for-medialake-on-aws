"""GET /entities/graph/model — what this tenant's graph holds, for a query planner.

Entity types, relationship types (allowed endpoints, cardinality) and what the data
holds for each: counts, observed endpoint pairs, edge metadata keys, and the kinds of
evidence that tie an entity to a segment. The assistant reads it before it plans a
multi-hop graph search, because both vocabularies are tenant-defined.

Counts come from the asynchronous OpenSearch read plane and can lag DynamoDB. When
the read plane is unavailable the catalog is still returned with null counts and
``countsAvailable: false`` (a 200, since the catalog is authoritative on its own).

The path says ``model`` rather than ``schema``: the assistant gateway's OpenAPI document
is 3.0.x, and a guard (``tests/schema/test_openapi_contract.py``) keeps any route naming
"schema" out of a pre-3.1 document, because that family is reserved for Schema Service
routes whose JSON Schema bodies 3.0 cannot carry.

Registered with the literal two-segment routes, before any ``/entities/<entity_id>/*``
matcher, so ``graph`` is never read as an entity id.
"""

from domain.graph_schema import build_graph_schema
from handler import app, logger, tracer
from infra.search_gateway import (
    SearchUnavailableError,
    entity_facet_counts,
    graph_edge_statistics,
)
from routes.list_entity_types import entity_type_catalog
from routes.list_relationship_types import relationship_type_catalog

from shared_utilities import get_current_context, json_response


@app.get("/entities/graph/model")
@tracer.capture_method
def get_graph_schema():
    """Return the tenant's graph schema (see module docstring)."""
    ctx = get_current_context()
    entity_types = entity_type_catalog(ctx.tenant_id)
    relationship_types = relationship_type_catalog(ctx.tenant_id)

    entity_counts: dict[str, int] | None
    try:
        facets = entity_facet_counts(ctx.tenant_id)
        entity_counts = {
            str(entry["entity_type_id"]): int(entry["count"]) for entry in facets["by_type"]
        }
    except SearchUnavailableError:
        logger.warning("graph schema: entity counts unavailable", exc_info=True)
        entity_counts = None

    try:
        edge_statistics = graph_edge_statistics(ctx.tenant_id)
    except SearchUnavailableError:
        logger.warning("graph schema: edge statistics unavailable", exc_info=True)
        edge_statistics = None

    payload = build_graph_schema(
        entity_types=entity_types,
        relationship_types=relationship_types,
        entity_counts=entity_counts,
        edge_statistics=edge_statistics,
    )
    response = json_response(data=payload)
    response.headers["Cache-Control"] = "private"
    return response
