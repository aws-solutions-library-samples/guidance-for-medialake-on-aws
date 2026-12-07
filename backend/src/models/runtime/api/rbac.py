"""In-handler permission re-assertion for ``modelctl-api``.

The edge authorizer already maps every route to a ``platform.*`` capability in
``route_permissions.py`` (the platform carve-out: a tenant ``*:*`` never satisfies it).
The handler asserts the same capability again from the request context, so a mis-mounted
or mis-mapped route still fails closed.
"""

from __future__ import annotations

from shared_utilities import get_current_context
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext

__all__ = ["LOCATIONS_READ", "MODELS_MANAGE", "MODELS_READ", "require_permission"]

LOCATIONS_READ = "platform.locations:read"
LOCATIONS_MANAGE = "platform.locations:manage"
MODELS_READ = "platform.models:read"
#: Previews, install, upgrade, delete-version, uninstall and retry.
MODELS_MANAGE = "platform.models:manage"


def require_permission(permission: str) -> RequestContext:
    """The request context if it holds ``permission`` (carve-out honoured); else 403."""
    ctx = get_current_context()
    if not ctx.has_permission(permission):
        raise ForbiddenError(f"missing required permission: {permission}")
    return ctx
