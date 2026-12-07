"""GET /entities/facets — tenant-scoped default-visible entity counts.

Counts come from the asynchronous OpenSearch projection and can lag canonical
DynamoDB writes. Projection failure is a 503, never an authoritative-looking
zero response.

With ``?type=<slug>`` the response also lists that type's filterable and sortable
metadata fields, each filterable one with its value counts, under the request's
``field.<name>`` filters (repeat a parameter for OR). A field's own selection does not
narrow its own counts. ``lifecycleState`` works as on ``GET /entities``.
"""

from domain.identity import VISIBLE_LIFECYCLE_STATES
from handler import app, logger, tracer
from infra.search_gateway import (
    SearchUnavailableError,
    entity_facet_counts,
    entity_field_facets,
)
from routes.entity_query import (
    SchemaUnavailableError,
    all_params,
    parse_field_query,
    query_fields_for,
)

from models import (
    EntityFacetCountResponse,
    EntityFacetsResponse,
    EntityFieldFacet,
    EntityFieldValueCount,
)
from shared_utilities import error_response, get_current_context, json_response


def _lifecycle(requested: str | None) -> frozenset[str] | None:
    if requested is None or not requested.strip():
        return VISIBLE_LIFECYCLE_STATES
    if requested.strip().lower() == "all":
        return None
    return frozenset(part.strip() for part in requested.split(",") if part.strip())


@app.get("/entities/facets")
@tracer.capture_method
def get_entity_facets():
    """Return the tenant's default-visible total and per-type counts."""
    ctx = get_current_context()
    params = all_params()
    entity_type = (params.get("type") or [None])[-1] or None
    try:
        fields = query_fields_for(ctx.tenant_id, entity_type)
    except SchemaUnavailableError:
        logger.warning("entity type schema unavailable", extra={"type": entity_type})
        return error_response(
            status_code=503,
            code="SCHEMA_UNAVAILABLE",
            message="The entity type's schema is temporarily unavailable; retry shortly",
        )
    field_filters, _ = parse_field_query(params, fields)

    try:
        counts = entity_facet_counts(ctx.tenant_id)
        by_field = (
            entity_field_facets(
                ctx.tenant_id,
                entity_type=entity_type,
                fields=fields,
                field_filters=field_filters,
                lifecycle_states=_lifecycle((params.get("lifecycleState") or [None])[-1]),
            )
            if entity_type and fields is not None
            else None
        )
    except SearchUnavailableError:
        logger.warning(
            "entity count facets unavailable",
            extra={"tenant_id": ctx.tenant_id},
            exc_info=True,
        )
        return error_response(
            status_code=503,
            code="ENTITY_FACETS_UNAVAILABLE",
            message="Entity count facets are temporarily unavailable",
        )

    response = EntityFacetsResponse(
        total=counts["total"],
        by_type=[EntityFacetCountResponse(**entry) for entry in counts["by_type"]],
    )
    if by_field is not None and fields is not None:
        response.entity_type = entity_type
        response.matching = by_field["total"]
        response.fields = [
            EntityFieldFacet(
                name=field.name,
                type=field.field_type,
                filterable=field.filterable,
                sortable=field.sortable,
                values=[
                    EntityFieldValueCount(**row) for row in by_field["fields"].get(field.name, [])
                ],
            )
            for field in sorted(fields.values(), key=lambda f: f.name)
        ]
    return json_response(response)
