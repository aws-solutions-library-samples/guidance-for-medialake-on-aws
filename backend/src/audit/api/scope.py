"""FGAC scope resolution shared by every /activity route.

One rule, applied identically everywhere: a tenant admin is HARD-scoped to
their own context tenant (a client-supplied tenant param is ignored, so they
can never see another tenant's records); a platform admin
(``platform.activity`` authority) may query cross-tenant, optionally narrowed
to one explicitly requested tenant.
"""

from typing import Any

from domain.events import FgacDenial

from shared_utilities import error_response, get_current_context
from shared_utilities.events import publish_event

#: Platform-plane scopes that unlock the cross-tenant lens. ``platform.*:*``
#: (the platform-operators set) satisfies all of them by hierarchy wildcard.
_PLATFORM_SCOPES = ("platform.activity:list", "platform.activity:read")


def resolve_scope(params: dict[str, Any]) -> tuple[str | None, bool]:
    """``(tenant_id, platform_scope)`` for the gateway, from context + params.

    * tenant admin → ``(own tenant, False)`` always.
    * platform admin + ``platformScope`` truthy and no tenant named →
      ``(None, True)`` — cross-tenant.
    * platform admin + ``tenantId`` named → ``(that tenant, False)``.
    """
    ctx = get_current_context()
    is_platform = any(ctx.has_permission(scope) for scope in _PLATFORM_SCOPES)
    requested_tenant = params.get("tenant_id") or params.get("tenantId")
    platform_flag = str(params.get("platform_scope") or params.get("platformScope") or "").lower()
    wants_platform = is_platform and (
        platform_flag in ("1", "true", "yes") or bool(requested_tenant)
    )
    if wants_platform:
        scope_tenant = requested_tenant or None  # None → cross-tenant
        return scope_tenant, scope_tenant is None
    return ctx.tenant_id, False


def fgac_denied_response(scope_tenant: str | None, action: str):
    """Publish the FgacDenial fact and answer 403 (shared by the /activity routes)."""
    ctx = get_current_context()
    denial = FgacDenial(
        tenant_id=scope_tenant or ctx.tenant_id or "platform",
        domain="audit",
        action=action,
        resource_scope="activity-events",
    )
    # Shared publisher: envelope + rejected-entry check.
    publish_event(denial)
    return error_response(
        status_code=403,
        code="FORBIDDEN",
        message="You are not authorized to perform this operation.",
    )
