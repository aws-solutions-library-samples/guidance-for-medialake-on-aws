"""GET /me/tenants, GET/PUT /me/active-tenant — the signed-in user's tenants (Users domain).

Memberships and the active-tenant pointer are written only through the shared
MembershipStore, which the Users domain owns.
"""

import os

from aws_lambda_powertools.metrics import MetricUnit
from domain.events import ActiveTenantChanged
from handler import app, tracer
from infra.self_service_repository import SelfServiceRepository
from me_models import (
    ActiveTenantResponse,
    SetActiveTenantRequest,
    TenantMembershipResponse,
)

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.membership import MembershipNotActiveError, MembershipNotFoundError

# Environment variables
_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")

# Initialize repository
_repository = SelfServiceRepository(_TABLE_NAME)


def _available(tenant_info: dict | None) -> bool:
    """Whether members can enter the tenant.

    The tenants display route reports ``available``. A tenant whose display could
    not be read counts as available: this check spares the user a switch the token
    would refuse, and the token (pre_token_gen) is what actually refuses it, so a
    tenants-API outage must not lock everyone out of switching.
    """
    return not tenant_info or tenant_info.get("available", True) is not False


@app.get("/me/tenants")
@tracer.capture_method
def get_my_tenants():
    """List tenants the current user belongs to."""
    ctx = get_current_context()
    user_id = ctx.user_id

    from handler import logger, metrics

    logger.info("Getting user tenants", extra={"user_id": user_id})
    metrics.add_metric(name="GetMyTenants", unit=MetricUnit.Count, value=1)

    memberships = _repository.get_user_memberships(user_id)
    active_record = _repository.get_active_tenant(user_id)
    # No active-tenant pointer → the user is in the lobby (matching the token
    # layer, which never fabricates "default"). Use None as the sentinel so no
    # membership is falsely flagged active when the user has no active tenant.
    active_tenant_id = active_record.get("tenant_id") if active_record else None

    results = []
    # One batched round trip for every tenant about to be rendered, instead of one per
    # row. The ids come from the user's OWN membership records, which is also what
    # establishes that the user may see each of these tenants' names.
    _repository.prime_tenant_displays([m.get("tenant_id", "") for m in memberships])

    for m in memberships:
        tid = m.get("tenant_id", "")
        tenant_info = _repository.get_tenant(tid)
        tenant_name = tenant_info.get("name", tid) if tenant_info else tid

        results.append(
            TenantMembershipResponse(
                tenantId=tid,
                name=tenant_name,
                role=m.get("role", "viewer"),
                isActive=tid == active_tenant_id,
                joinedAt=m.get("joined_at"),
                branding=tenant_info.get("branding") if tenant_info else None,
                available=_available(tenant_info),
            ).model_dump(mode="json")
        )

    return json_response(results)


@app.get("/me/active-tenant")
@tracer.capture_method
def get_active_tenant():
    """Get the current user's active tenant.

    Absence of an ACTIVE_TENANT pointer means the user is in the lobby — it must
    NOT be fabricated into ``"default"`` (the token layer, ``pre_token_gen``, never
    does: it returns None on absence). Mirror that contract here:
    - ACTIVE_TENANT pointer to an ACTIVE membership → that tenant;
    - no pointer but exactly one membership → auto-bind that sole membership
      (matches the token layer's ``_get_sole_membership``);
    - otherwise (zero, or 2+ memberships and no pointer) → lobby: return an empty
      ``tenantId`` so the client routes to the tenant picker rather than silently
      landing in "default".
    """
    ctx = get_current_context()
    user_id = ctx.user_id

    from handler import logger, metrics

    logger.info("Getting active tenant", extra={"user_id": user_id})
    metrics.add_metric(name="GetActiveTenant", unit=MetricUnit.Count, value=1)

    active_record = _repository.get_active_tenant(user_id)
    tenant_id = active_record.get("tenant_id") if active_record else None
    # The pointer counts only while its membership is active, as in the token
    # (pre_token_gen). A suspension leaves the pointer in place; reporting that
    # tenant would show the user in a tenant their token has no claims for.
    membership = _repository.get_membership(user_id, tenant_id) if tenant_id else None
    if not membership:
        tenant_id = None

    # Auto-bind a sole membership when there is no usable pointer (AC #2),
    # never guessing for a multi-tenant user.
    if not tenant_id:
        memberships = _repository.get_user_memberships(user_id)
        if len(memberships) == 1:
            membership = memberships[0]
            tenant_id = membership.get("tenant_id") or None

    # Lobby: no resolvable active tenant. Return an empty-tenant response rather
    # than fabricating "default" — the client treats empty tenantId as "pick a
    # tenant" (the field is optional-chained everywhere it's consumed).
    if not tenant_id:
        return json_response(ActiveTenantResponse(tenantId="", name="", role="viewer"))

    tenant_info = _repository.get_tenant(tenant_id)
    if not _available(tenant_info):
        # Suspended or inactive: the token carries no claims for it, so this is the
        # lobby, exactly as the token sees it.
        return json_response(ActiveTenantResponse(tenantId="", name="", role="viewer"))
    tenant_name = tenant_info.get("name", tenant_id) if tenant_info else tenant_id

    role = membership.get("role", "viewer") if membership else "viewer"

    response = ActiveTenantResponse(
        tenantId=tenant_id,
        name=tenant_name,
        role=role,
        branding=tenant_info.get("branding") if tenant_info else None,
    )

    return json_response(response)


@app.put("/me/active-tenant")
@tracer.capture_method
def set_active_tenant():
    """Set the current user's active tenant.

    PUT: it sets one value, and repeating the request leaves the same state.
    """
    ctx = get_current_context()
    user_id = ctx.user_id

    from handler import logger, metrics

    logger.info("Setting active tenant", extra={"user_id": user_id})
    metrics.add_metric(name="SetActiveTenant", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, SetActiveTenantRequest)

    membership = _repository.get_membership(user_id, request.tenantId)
    if not membership:
        # Not a member, or a membership that is suspended, invited or being removed.
        return error_response(403, "NOT_A_MEMBER", "You are not a member of this tenant")

    tenant_info = _repository.get_tenant(request.tenantId)
    if not _available(tenant_info):
        return error_response(
            403, "TENANT_INACTIVE", "That tenant is suspended or inactive and cannot be entered"
        )

    # A user switching out of the lobby has no previous tenant: carry "" in the
    # event, never the phantom "default" tenant. This is payload, not a key.
    previous_tenant_id = ctx.tenant_id or ""

    try:
        # Atomic with an active-membership check: a removal or suspension that
        # lands after the read above is still refused here.
        _repository.set_active_tenant(user_id, request.tenantId)
    except (MembershipNotFoundError, MembershipNotActiveError):
        return error_response(403, "NOT_A_MEMBER", "You are not a member of this tenant")

    publish_event(
        ActiveTenantChanged(
            user_id=user_id,
            tenant_id=request.tenantId,
            previous_tenant_id=previous_tenant_id,
            new_tenant_id=request.tenantId,
        )
    )

    tenant_name = tenant_info.get("name", request.tenantId) if tenant_info else request.tenantId

    response = ActiveTenantResponse(
        tenantId=request.tenantId,
        name=tenant_name,
        role=membership.get("role", "viewer"),
        branding=tenant_info.get("branding") if tenant_info else None,
    )

    logger.info(
        "Active tenant updated",
        extra={"user_id": user_id, "tenant_id": request.tenantId},
    )

    return json_response(response)
