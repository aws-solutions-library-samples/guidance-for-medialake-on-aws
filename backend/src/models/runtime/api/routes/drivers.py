"""Runtime driver registry read route.

    GET /models/runtime/drivers

Lists every entry of the trusted registry bundled with this function: id, version,
acceptance state, image contracts and capability declaration. The control and
invocation adapters (code module paths) and the config schema path are never exposed.
``platform.models:read``, mapped in the platform carve-out and re-asserted here.
"""

from __future__ import annotations

from shared_utilities import json_response

from .. import deps
from ..handler import app, tracer
from ..models import DriverListResponse, DriverResponse
from ..rbac import MODELS_READ, require_permission


@app.get("/models/runtime/drivers")
@tracer.capture_method
def list_drivers():
    require_permission(MODELS_READ)
    entries = deps.registry().entries
    return json_response(
        DriverListResponse(items=[DriverResponse.from_entry(e) for e in entries]), app=app
    )
