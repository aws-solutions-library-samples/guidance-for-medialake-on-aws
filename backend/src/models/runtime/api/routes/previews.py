"""Placement preview routes.

    POST /models/runtime/placement-previews            platform.models:manage
    GET  /models/runtime/placement-previews/<previewId>  platform.models:read

Currently this evaluates ``install`` and ``upgrade`` previews on a ``single`` home member. A
preview is an evaluation without side effects on the Model: each call stores a new,
immutable ``PREVIEW#`` item with a server-generated ULID, so it takes no
``Idempotency-Key`` (the mutating call that consumes it does). A refusal is a ``201``
with ``status: refused`` and the recorded code; an unknown or deleted preview is
``404 PREVIEW_NOT_FOUND`` or ``410 PREVIEW_EXPIRED`` by its ULID age.
"""

from __future__ import annotations

from shared_utilities import json_response

from .. import service
from ..errors import translate_errors
from ..handler import app, tracer
from ..models import PreviewResponse
from ..rbac import MODELS_MANAGE, MODELS_READ, require_permission
from ..requests import PreviewCreateBody, parse_body


@app.post("/models/runtime/placement-previews")
@tracer.capture_method
@translate_errors
def create_placement_preview():
    ctx = require_permission(MODELS_MANAGE)
    body = parse_body(app, PreviewCreateBody)
    rt = service.runtime()
    preview = service.create_preview(rt, body, actor=ctx.user_id or "unknown")
    return json_response(
        PreviewResponse.from_preview(preview, now=rt.clock()), status_code=201, app=app
    )


@app.get("/models/runtime/placement-previews/<preview_id>")
@tracer.capture_method
@translate_errors
def get_placement_preview(preview_id: str):
    require_permission(MODELS_READ)
    rt = service.runtime()
    preview = service.get_preview(rt, preview_id)
    return json_response(PreviewResponse.from_preview(preview, now=rt.clock()), app=app)
