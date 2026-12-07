"""Which tenant a satellite route acts for.

Satellite routes act for the caller's tenant. Runtime-model locations need ``PLATFORM``-owned
satellites, and ``PLATFORM`` is a reserved tenant no request can select. So a route may be
called with ``?owner=platform``: it then acts for ``PLATFORM``, and only when the caller holds
``platform.locations:manage`` (the permission that attaches locations). Any other ``owner`` value
is refused, never silently ignored.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, ForbiddenError

PLATFORM_TENANT = "PLATFORM"
PLATFORM_PERMISSION = "platform.locations:manage"


def satellite_owner(ctx: Any, app: Any) -> str:
    params = app.current_event.query_string_parameters or {}
    owner = (params.get("owner") or "").strip().lower()
    if not owner or owner == "tenant":
        return ctx.tenant_id
    if owner != "platform":
        raise BadRequestError("owner is tenant or platform")
    if not ctx.has_permission(PLATFORM_PERMISSION):
        raise ForbiddenError(f"{PLATFORM_PERMISSION} is required for PLATFORM satellites")
    return PLATFORM_TENANT
