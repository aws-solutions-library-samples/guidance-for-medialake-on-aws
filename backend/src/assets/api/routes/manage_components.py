"""Per-representation component management (Components are owned by a Representation).

POST   /assets/<asset_id>/representations/<rep_id>/components
GET    /assets/<asset_id>/representations/<rep_id>/components
DELETE /assets/<asset_id>/representations/<rep_id>/components/<component_id>

The POST is an **upsert keyed by role**, not an append. The component id derives from
``(representation_id, role)``, so a redelivered or retried write targets the same
component instead of minting a second one — which is what the previous
``comp-{random}`` per call did, silently duplicating a stem or caption track on every
retry. Writing a role that already exists with different bytes replaces that role's
essence, which is what "regenerate this track" means.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.events import ComponentLocationAdded, ComponentRemoved
from domain.representation_request import ComponentIn
from domain.representation_service import add_or_replace_component, restate_representation_size
from domain.roles import RoleError
from domain.source_renditions import (
    READ_ONLY_MESSAGE,
    SOURCE_RENDITION_READ_ONLY,
    is_rendition_representation,
)
from handler import app, tracer
from infra.location_resolver import LocationResolver
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import error_response
from shared_utilities.events import publish_event

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_locations = LocationResolver(
    RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))
)


@app.post("/assets/<asset_id>/representations/<rep_id>/components")
@tracer.capture_method
def add_component(asset_id: str, rep_id: str):
    """Add or replace a component (with its locations) on an existing representation."""
    ctx = get_current_context()
    body = parse_request_body(app, ComponentIn)
    _locations.bind_all(ctx.tenant_id, body.locations)

    representation = _repository.get_representation(ctx.tenant_id, asset_id, rep_id)
    if representation is None:
        raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}")
    if is_rendition_representation(rep_id, representation):
        return error_response(409, SOURCE_RENDITION_READ_ONLY, READ_ONLY_MESSAGE)

    try:
        written = add_or_replace_component(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            representation_id=rep_id,
            structure=representation.get("structure", "single_file"),
            comp_in=body,
        )
    except RoleError as exc:
        # A role illegal for this structure is the caller's mistake and is fixable from
        # the message, so it is a 400 naming the slot rather than a stored row nothing
        # will ever resolve.
        raise BadRequestError(str(exc)) from exc

    comp_id = written["component_id"]
    for location, location_id in zip(body.locations, written["location_ids"], strict=True):
        publish_event(
            ComponentLocationAdded(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                component_id=comp_id,
                location_id=location_id,
                provider=location.provider,
                root_id=location.root_id,
                key=location.key,
                uri=location.uri,
                storage_class=location.storage_class,
                content_hash=body.content_hash or "",
            )
        )

    return json_response(
        data={
            "assetId": asset_id,
            "representationId": rep_id,
            "componentId": comp_id,
            "role": written["role"],
            "replaced": written["replaced"],
            "locationIds": written["location_ids"],
            # Restated from the components, so a caller can see the total it just
            # changed rather than reading a value that went stale on this write.
            "sizeBytes": written["size_bytes"],
        },
        status_code=200 if written["replaced"] else 201,
    )


@app.get("/assets/<asset_id>/representations/<rep_id>/components")
@tracer.capture_method
def list_components(asset_id: str, rep_id: str):
    """List a representation's components."""
    ctx = get_current_context()
    if _repository.get_representation(ctx.tenant_id, asset_id, rep_id) is None:
        raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}")
    components = _repository.get_components(ctx.tenant_id, asset_id, rep_id)
    return json_response(data={"components": components}, preserve_keys={"components"})


@app.delete("/assets/<asset_id>/representations/<rep_id>/components/<component_id>")
@tracer.capture_method
def remove_component(asset_id: str, rep_id: str, component_id: str):
    """Remove a component and its locations from a representation."""
    ctx = get_current_context()
    if _repository.get_component(ctx.tenant_id, asset_id, rep_id, component_id) is None:
        raise NotFoundError(f"Component {component_id} not found")
    if is_rendition_representation(
        rep_id, _repository.get_representation(ctx.tenant_id, asset_id, rep_id)
    ):
        return error_response(409, SOURCE_RENDITION_READ_ONLY, READ_ONLY_MESSAGE)

    _repository.delete_component(ctx.tenant_id, asset_id, rep_id, component_id)
    # The representation's size is the sum of its components, so removing one changes
    # it. Restating here is what keeps the total from drifting upward forever.
    size = restate_representation_size(
        _repository, tenant_id=ctx.tenant_id, asset_id=asset_id, representation_id=rep_id
    )
    publish_event(
        ComponentRemoved(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            component_id=component_id,
            removed_by=ctx.user_id,
        )
    )
    return json_response(
        data={"componentId": component_id, "representationId": rep_id, "sizeBytes": size}
    )
