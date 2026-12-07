"""Shared access checks for the users admin routes."""

from shared_utilities import get_current_context
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext, require_tenant_id


def require_capability(capability: str) -> RequestContext:
    """Return the request context if the caller holds ``capability``, else 403.

    Checks the exact capability through the shared permission matcher instead
    of ``ctx.is_admin``, which the request context documents as retired as an
    authority source. The matcher honours wildcards (a tenant admin's ``*:*``
    satisfies ``users:update``) and the platform carve-out.
    """
    ctx = get_current_context()
    if not ctx.has_permission(capability):
        raise ForbiddenError(f"Missing required permission: {capability}")
    return ctx


def require_tenant_capability(capability: str) -> tuple[RequestContext, str]:
    """``require_capability`` plus the caller's tenant id (401 when absent)."""
    ctx = require_capability(capability)
    return ctx, require_tenant_id(ctx)
