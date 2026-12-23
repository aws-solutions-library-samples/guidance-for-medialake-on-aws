"""Universal mentionable-directory route.

``GET /assets/comments/mentionable?q=&kind=&limit=`` returns tenant principals
(users and teams) for an @mention picker. The resolution logic lives in the
shared ``shared_utilities.directory`` client so any picker reuses it.

**Why the path sits under ``/assets``.** Each API Lambda is exposed as exactly
one API Gateway resource pair (``/{resource_path}`` + ``/{resource_path}/{proxy+}``),
and this route is served by the assets Lambda. A top-level ``/directory`` path
would therefore never reach it — the request would fall through to SigV4 parsing
and 403 at the edge. Keeping the route
inside the assets namespace makes it reachable with no extra API Gateway wiring.
The three-segment literal path cannot collide with ``/assets/{asset_id}`` (two
segments) or ``/assets/{asset_id}/comments`` (different final segment).

Gated by the authorizer on ``assets.comments:write`` — the "can discuss"
capability — NOT ``users:list``, so a commenter who is not a user admin can
still see people to mention (mirrors ``collections/shareable-principals``).
"""

from __future__ import annotations

from typing import Any

from handler import app, tracer

from shared_utilities import get_current_context, json_response
from shared_utilities.directory import search_mentionable
from shared_utilities.pagination import parse_page_size

_SOURCE_SERVICE = "AssetsService"
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 50


@app.get("/assets/comments/mentionable")
@tracer.capture_method
def mentionable() -> Any:
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    query = params.get("q", "")
    # Default to "all" so the picker offers users AND teams in one list.
    kind = params.get("kind", "all")

    limit = parse_page_size(params, "limit", default=_DEFAULT_LIMIT, maximum=_MAX_LIMIT)

    candidates = search_mentionable(
        ctx.tenant_id,
        query=query,
        kind=kind,
        limit=limit,
        source_service=_SOURCE_SERVICE,
    )
    items = [c.to_dict() for c in candidates]
    return json_response(data=items, convert_case=False)
