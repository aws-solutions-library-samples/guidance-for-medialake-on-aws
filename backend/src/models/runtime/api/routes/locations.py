"""Runtime location read routes.

    GET  /models/runtime/locations
    GET  /models/runtime/locations/<locationId>
    POST /models/runtime/locations                 platform.locations:manage
    PATCH  /models/runtime/locations/<locationId>          enable, disable, residency, cost tier
    POST   /models/runtime/locations/<locationId>/probe    probe now
    DELETE /models/runtime/locations/<locationId>          decommission
    GET    /models/runtime/locations/<locationId>/health
    GET    /models/runtime/locations/<locationId>/capabilities

Read-only. This lists only what the table holds, which is ``home`` (written by the
home-location custom resource). Both routes are ``platform.locations:read``, mapped in the
platform carve-out of ``route_permissions.py`` and re-asserted here. Responses are the
explicit :class:`~..models.LocationResponse` projection: no role ARN, external ID,
signing key ARN or bucket policy ever leaves the table through them.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger

from shared_utilities import json_response
from shared_utilities.exceptions import NotFoundError

from .. import deps, service
from ..errors import translate_errors
from ..handler import app, tracer
from ..idempotency import require_idempotency_key
from ..models import (
    CAPABILITY_KEYS,
    EnabledDriverResponse,
    LocationAccepted,
    LocationCapabilitiesResponse,
    LocationCreated,
    LocationHealthResponse,
    LocationListResponse,
    LocationResponse,
)
from ..rbac import LOCATIONS_MANAGE, LOCATIONS_READ, require_permission
from ..requests import CreateLocationBody, UpdateLocationBody, parse_body

logger = Logger(child=True)


@app.get("/models/runtime/locations")
@tracer.capture_method
def list_locations():
    require_permission(LOCATIONS_READ)
    locations = deps.runtime_table().list_locations()
    return json_response(
        LocationListResponse(
            items=[LocationResponse.from_location(loc, _satellite(loc)) for loc in locations]
        ),
        app=app,
    )


@app.get("/models/runtime/locations/<location_id>")
@tracer.capture_method
def get_location(location_id: str):
    require_permission(LOCATIONS_READ)
    location = deps.runtime_table().get_location(location_id)
    if location is None:
        raise NotFoundError(f"location {location_id!r} not found")
    return json_response(LocationResponse.from_location(location, _satellite(location)), app=app)


def _satellite(location):  # noqa: ANN001, ANN202 — Location → satellite record or None
    """A satellite location's record, for its account and region (never stored on the item)."""
    ref = location.satellite_ref
    reader = deps.satellites()
    if ref is None or reader is None:
        return None
    return reader.get(ref.satellite_id)


@app.post("/models/runtime/locations")
@tracer.capture_method
@translate_errors
def create_location():
    """Attach a location to a PLATFORM satellite; ``registering`` until its foundation exists."""
    ctx = require_permission(LOCATIONS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, CreateLocationBody)
    result, _ = service.create_location(
        service.runtime(), body, key, actor=ctx.user_id or "unknown"
    )
    return json_response(
        LocationCreated(location_id=result["location_id"], status=result["status"]),
        status_code=202,  # accepted: registering until its foundation exists
        app=app,
    )


def _accepted(result: dict) -> object:
    return json_response(
        LocationAccepted(
            location_id=result["location_id"],
            status=result["status"],
            record_version=result.get("record_version"),
        ),
        status_code=202,
        app=app,
    )


@app.patch("/models/runtime/locations/<location_id>")
@tracer.capture_method
@translate_errors
def update_location(location_id: str):
    """Enable, disable, residency or cost tier, under ``recordVersion``. Installs nothing."""
    ctx = require_permission(LOCATIONS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, UpdateLocationBody)
    result, _ = service.update_location(
        service.runtime(), location_id, body, key, actor=ctx.user_id or "unknown"
    )
    return _accepted(result)


@app.post("/models/runtime/locations/<location_id>/probe")
@tracer.capture_method
@translate_errors
def probe_location(location_id: str):
    ctx = require_permission(LOCATIONS_MANAGE)
    key = require_idempotency_key(app)
    result, _ = service.probe_location(
        service.runtime(), location_id, key, actor=ctx.user_id or "unknown"
    )
    return _accepted(result)


@app.delete("/models/runtime/locations/<location_id>")
@tracer.capture_method
@translate_errors
def decommission_location(location_id: str):
    """Decommission a satellite location: cleanup, then the foundation, then the release.

    ``?force=true`` removes the Deployments there first.
    """
    ctx = require_permission(LOCATIONS_MANAGE)
    key = require_idempotency_key(app)
    params = app.current_event.query_string_parameters or {}
    force = str(params.get("force", "")).lower() == "true"
    result, _ = service.decommission_location(
        service.runtime(), location_id, key, actor=ctx.user_id or "unknown", force=force
    )
    return _accepted(result)


@app.get("/models/runtime/locations/<location_id>/health")
@tracer.capture_method
@translate_errors
def location_health(location_id: str):
    require_permission(LOCATIONS_READ)
    view = service.location_health(service.runtime(), location_id)
    return json_response(LocationHealthResponse(**view), app=app)


@app.get("/models/runtime/locations/<location_id>/capabilities")
@tracer.capture_method
def location_capabilities(location_id: str):
    require_permission(LOCATIONS_READ)
    location = deps.runtime_table().get_location(location_id)
    if location is None:
        raise NotFoundError(f"location {location_id!r} not found")
    return json_response(
        LocationCapabilitiesResponse(
            location_id=location_id,
            drivers=[
                EnabledDriverResponse(
                    id=d.id,
                    version_range=d.version_range,
                    capabilities={k: v for k, v in d.capabilities.items() if k in CAPABILITY_KEYS},
                )
                for d in location.drivers
            ],
        ),
        app=app,
    )
