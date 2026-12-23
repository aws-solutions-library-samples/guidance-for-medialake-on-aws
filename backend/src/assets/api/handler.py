"""Assets API Lambda handler."""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.storage_roots import LocationRefused

from shared_utilities import api_middleware, register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)


@app.exception_handler(LocationRefused)
def _location_refused(ex: LocationRefused):
    """A Location naming a root the tenant does not have, or a key outside it."""
    from shared_utilities.api_helpers import error_response

    return error_response(ex.status, ex.code, ex.message, field="rootId")


def _fence_core_reader(tenant_id: str, asset_id: str):
    """Strongly-consistent core read for the lifecycle fence (module-level, replaceable)."""
    import os

    from infra.repositories import AssetRepository

    global _FENCE_REPOSITORY
    if _FENCE_REPOSITORY is None:
        _FENCE_REPOSITORY = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
    return _FENCE_REPOSITORY.find_meta_core(tenant_id, asset_id)


_FENCE_REPOSITORY = None
#: The fence's core reader. Tests replace it; production keeps the repository read.
fence_core_reader = _fence_core_reader


def _lifecycle_fence(app: APIGatewayRestResolver, next_middleware):  # noqa: ANN001
    """Refuse a write the asset's lifecycle state does not allow (409 INVALID_STATE).

    The policy is the table in ``domain/lifecycle_fence.py``. One strongly-consistent
    core read for a fenced route; unfenced routes pay nothing. A missing asset passes
    through so the route answers its own 404. A race with a lifecycle command can still
    let one write land just after an archive or trash; Unit G's purge fence closes that
    window for purge.
    """
    from domain.lifecycle import state_of
    from domain.lifecycle_fence import fenced_states

    event = app.current_event
    fenced = fenced_states(event.http_method, event.path)
    if fenced is not None:
        import sys

        # The replaceable reader lives on this module. Look it up by this module's own
        # name: Lambda runs the file as the top-level module `handler`, so there is no
        # `api` package to import it through (a dotted import crashed every fenced
        # write with ModuleNotFoundError).
        _self = sys.modules[__name__]

        from shared_utilities import get_current_context
        from shared_utilities.exceptions import MediaLakeError

        asset_id, allowed = fenced
        core = _self.fence_core_reader(get_current_context().tenant_id, asset_id)
        if core is not None and state_of(core) not in allowed:
            state = state_of(core).value
            raise MediaLakeError(
                f"Asset {asset_id} is {state}; this change is not allowed in that state",
                error_code="INVALID_STATE",
                status_code=409,
                details={"assetId": asset_id, "state": state},
            )
    return next_middleware(app)


app.use(middlewares=[_lifecycle_fence])

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="assets",
    checks=(dynamo_table_check("assets-table", table_env="ASSETS_TABLE_NAME"),),
)


# Import route files to register routes with the app.
# resolve_batch (literal POST /assets/resolve) MUST be imported before
# resolve_asset (parametric POST /assets/<asset_id>/resolve) so the
# literal route is registered first — belt-and-suspenders alongside
# Powertools' built-in literal-wins-over-parametric matching.
from routes import (  # noqa: E402, F401
    asset_previews,
    comments,
    create_asset,
    delete_asset,
    directory,
    duplicate_review,
    get_asset,
    link_as_version,
    link_snapshot,
    lookup_by_checksum,
    lookup_by_location,
    manage_base,
    manage_components,
    manage_editions,
    manage_embedded,
    manage_embedding_sets,
    manage_identifiers,
    manage_lifecycle,
    manage_media_timeline,
    manage_metadata,
    manage_relationship_sets,
    manage_relationships,
    manage_representation_metadata,
    manage_segments,
    manage_share_links,
    manage_source_facts,
    manage_source_renditions,
    manage_thumbnail_crop,
    manage_versions,
    playback_link,
    provenance_declarations,
    reclassify_asset,
    reclassify_representation,
    register_representation,
    remove_representation,
    resolve_asset,
    resolve_batch,
    storage_tiering,
    update_asset,
    update_location,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Assets API."""
    return app.resolve(event, context)
