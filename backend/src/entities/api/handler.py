"""Entities API Lambda handler."""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The code ``domain.write_errors.ENTITY_TOO_LARGE`` (not imported: the handler module
#: loads before the route modules and keeps its imports minimal).
_ENTITY_TOO_LARGE = "ENTITY_TOO_LARGE"


def count_size_refusal(error: Exception | str) -> None:
    """Count one ``EntitySizeRefusals`` when *error* (or an error code) is ENTITY_TOO_LARGE.

    Called from every path that reports a size refusal: the single-route exception handler,
    the batch, and bulk delete. Never raises: telemetry must not change the answer.
    """
    try:
        code = error if isinstance(error, str) else str(getattr(error, "error_code", "") or "")
        if code == _ENTITY_TOO_LARGE:
            metrics.add_metric(name="EntitySizeRefusals", unit=MetricUnit.Count, value=1)
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning("size refusal metric not emitted", exc_info=True)


app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app, on_media_lake_error=count_size_refusal)

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="entities",
    checks=(
        dynamo_table_check("entities-data-table", table_env="ENTITIES_DATA_TABLE_NAME"),
        dynamo_table_check("entities-control-table", table_env="ENTITIES_CONTROL_TABLE_NAME"),
    ),
)


# Import route files to register routes with the app.
# NOTE: the literal two-segment GET routes MUST be imported before get_entity so
# "/entities/types", "/entities/relationship-types", "/entities/facets",
# "/entities/face-collection",
# "/entities/match-exclusions" and "/entities/by-evidence" are registered
# before the
# "/entities/<entity_id>" matcher — all are 2-segment GET routes and first
# registered wins in Powertools, so get_entity would otherwise swallow them and
# look up an entity named "face-collection". The same holds one segment deeper
# for the literal "/entities/geo/*" lookup routes (geo_places) against the
# "/entities/<entity_id>/<x>" matchers, and for the literal "/entities/platform/*"
# management routes (platform_face_indexes) against every entity-id wildcard.
from routes import (  # noqa: E402, F401, I001 — order is significant: literal type routes first
    list_entity_types,
    list_relationship_types,
    entity_facets,
    # Literal /entities/graph/model: before every /entities/<entity_id>/* matcher.
    graph_schema,
    # Registers the LITERAL /entities/art-credits, so it must precede the dynamic
    # /entities/<entity_id> matcher in get_entity — otherwise Powertools matches
    # that first and looks up an entity named "art-credits".
    key_art,
    face_collection,
    # Literal POST /entities/batch; before any dynamic /entities/<entity_id> route.
    batch,
    # Literal POST /entities/batch-get (read by ids), same reason.
    read_by_ids,
    # Literal POST /entities/resolve, same reason (person-resolution).
    person_resolve,
    person_split,
    # Literal /entities/trash and /entities/trash/empty*, same reason.
    trash,
    match_exclusions,
    by_evidence,
    # LITERAL /entities/settings/voiceprints, before every /entities/<entity_id>/<x>.
    voice_settings,
    # LITERAL /entities/settings/faces (the tenant face switch), same reason.
    face_settings,
    # LITERAL POST /entities/identity/name-variant-scan, same reason.
    identity_scan,
    # LITERAL /entities/voices/* (the voice registry), before every
    # /entities/<entity_id>/* matcher: /entities/voices/labels would otherwise be read
    # as the entity "voices", and /entities/voices/<id>/merge as an entity merge.
    voices,
    # LITERAL /entities/faces/clusters/*, /entities/faces/labels and
    # /entities/faces/proposals (the face-cluster registry, person-faces), same reason.
    face_registry,
    # LITERAL /entities/identity/conflicts and /entities/identity/human-decisions.
    identity_conflicts,
    # LITERAL POST /entities/identity/evidence-agreements (the post-fusion merge).
    identity_agreements,
    maps_proxy,
    geo_places,
    # Literal POST /entities/import/omc — registered with the literal block for the
    # same reason as the routes above, though no dynamic POST matcher shadows it today.
    omc_import,
    platform_face_indexes,
    asset_relationships,
    context_summary,
    lineage_traverse,
    core_versions,
    create_entity,
    entity_activity,
    delete_entity,
    evidence,
    faces,
    get_entity,
    get_entity_graph,
    identify,
    face_mint,
    # LITERAL /entities/faces/transient-collections (person-faces).
    transient_collections,
    identity_transitions,
    list_entities,
    location,
    primary_asset,
    provenance,
    relationships,
    rollups,
    search_entities_semantic,
    section_assets,
    section_relationships,
    update_entity,
    versioned_metadata,
)


@api_middleware(logger, tracer, metrics)
def _resolve(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    return app.resolve(event, context)


def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Entities API.

    The scheduled keep-warm invocation is answered here, before the API middleware: it is
    not an API request, carries no caller, and must not count as API traffic.
    """
    from keep_warm import is_keep_warm, keep_warm

    if is_keep_warm(event):
        return keep_warm(logger)
    return _resolve(event, context)
