"""Hub preflight and Hub import token routes.

    POST /models/runtime/preflights                 platform.models:manage
    GET  /models/runtime/preflights/<preflightId>   platform.models:read
    PUT  /models/runtime/hub-token                  platform.models:manage
    GET  /models/runtime/hub-token                  platform.models:read

A preflight is started, not run, here: the API holds ``states:StartExecution`` on
``modelctl-preflight`` and nothing that reaches the Hub. It returns ``202`` with the running
preflight; ``GET`` shows the result once the trusted finalizer records it.

``PUT hub-token`` writes the value to the deployment's secret and starts ``TOKEN_CHECK``. The
response, the table and the audit event never contain the value; ``GET`` returns its state
(``pending``, ``valid`` or ``invalid`` with the reason and the account it belongs to).
"""

from __future__ import annotations

from shared_utilities import json_response

from .. import service
from ..errors import translate_errors
from ..handler import app, tracer
from ..models import HubTokenResponse, PreflightResponse
from ..rbac import MODELS_MANAGE, MODELS_READ, require_permission
from ..requests import HubTokenBody, PreflightCreateBody, parse_body


@app.post("/models/runtime/preflights")
@tracer.capture_method
@translate_errors
def create_preflight():
    ctx = require_permission(MODELS_MANAGE)
    body = parse_body(app, PreflightCreateBody)
    rt = service.runtime()
    preflight = service.create_preflight(rt, body, actor=ctx.user_id or "unknown")
    return json_response(
        PreflightResponse.from_preflight(preflight, now=rt.clock()), status_code=202, app=app
    )


@app.get("/models/runtime/preflights/<preflight_id>")
@tracer.capture_method
@translate_errors
def get_preflight(preflight_id: str):
    require_permission(MODELS_READ)
    rt = service.runtime()
    preflight = service.get_preflight(rt, preflight_id)
    return json_response(PreflightResponse.from_preflight(preflight, now=rt.clock()), app=app)


@app.put("/models/runtime/hub-token")
@tracer.capture_method
@translate_errors
def set_hub_token():
    ctx = require_permission(MODELS_MANAGE)
    body = parse_body(app, HubTokenBody)
    rt = service.runtime()
    record = service.set_hub_token(rt, body, actor=ctx.user_id or "unknown")
    return json_response(HubTokenResponse.from_record(record), status_code=202, app=app)


@app.get("/models/runtime/hub-token")
@tracer.capture_method
@translate_errors
def get_hub_token():
    require_permission(MODELS_READ)
    rt = service.runtime()
    return json_response(HubTokenResponse.from_record(service.get_hub_token(rt)), app=app)
