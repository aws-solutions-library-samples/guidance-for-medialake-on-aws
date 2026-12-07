"""``GET /reviews/directory`` — the people and teams review surfaces pick from.

Requesting a review, reassigning it and rendering requester/assignee names all need the
tenant's people. The platform's ``GET /users`` / ``GET /teams`` are administrative
(``users:list`` / ``teams:list``), so for every non-admin role — editors are the normal
requesters and reviewers — the picker was empty and names rendered as raw ids.

This route is gated on ``reviews:read`` and makes the privileged read on the Reviews
service's own identity (``reviews-service``, list capabilities only), the same pattern as
``collections/shareable-principals`` and ``assets/comments/mentionable``. It returns only
id + display name + email for users and id + name for teams.

A failed directory read is a 503, never an empty list: an empty picker reads as "nobody is
eligible", which is exactly the misleading state this route exists to remove.

A static path, so the resolver tries it before the dynamic ``/reviews/<review_id>``
(Powertools matches static routes first, as for ``/reviews/queue``).
"""

from __future__ import annotations

import time
from typing import Any

from handler import app, tracer

from shared_utilities import get_current_context, json_response
from shared_utilities.directory import list_tenant_teams, list_tenant_users
from shared_utilities.exceptions import DependencyUnavailableError

SOURCE_SERVICE = "reviews-service"

#: Per-tenant cache. A name at most a minute stale is harmless; the bound keeps a warm
#: Lambda from serving old data indefinitely. Keyed by tenant so one tenant's directory
#: is never served to another. Only non-empty results are cached, so a transient
#: directory failure is not extended for a minute.
_TTL_SECONDS = 60
_cache: dict[str, tuple[float, dict[str, list[dict[str, str]]]]] = {}


def _display_name(user: dict[str, Any]) -> str:
    name = f"{user.get('givenName') or ''} {user.get('familyName') or ''}".strip()
    return name or user.get("email") or user.get("userId") or ""


def build_directory(tenant_id: str) -> dict[str, list[dict[str, str]]]:
    """Users and teams for ``tenant_id``, sorted by display name."""
    now = time.monotonic()
    hit = _cache.get(tenant_id)
    if hit is not None and now - hit[0] < _TTL_SECONDS:
        return hit[1]

    users = [
        {"id": u["userId"], "displayName": _display_name(u), "email": u.get("email") or ""}
        for u in list_tenant_users(tenant_id, source_service=SOURCE_SERVICE)
        if u.get("userId")
    ]
    teams = [
        {"id": t["teamId"], "name": t.get("name") or t["teamId"]}
        for t in list_tenant_teams(tenant_id, source_service=SOURCE_SERVICE)
        if t.get("teamId")
    ]
    if not users:
        # Every tenant has at least the caller, so no users means the read failed.
        raise DependencyUnavailableError(
            "users-directory", "The people directory is temporarily unavailable"
        )
    result = {
        "users": sorted(users, key=lambda u: u["displayName"].lower()),
        "teams": sorted(teams, key=lambda t: t["name"].lower()),
    }
    _cache[tenant_id] = (now, result)
    return result


@app.get("/reviews/directory")
@tracer.capture_method
def directory() -> Any:
    ctx = get_current_context()
    return json_response(data=build_directory(ctx.tenant_id), convert_case=False)
