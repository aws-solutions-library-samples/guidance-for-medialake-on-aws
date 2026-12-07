"""Tenant member management routes."""

import os

from handler import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.events import (
    MemberAdded,
    MemberReactivated,
    MemberRemoved,
    MemberRoleUpdated,
    MemberSuspended,
)
from domain.models import MembershipStatus, Tenant
from models import AddMemberRequest, TenantMemberResponse, UpdateMemberRoleRequest
from infra.repository import TenantRepository, MemberRepository
from infra.identity_directory import member_projection
from infra.tenant_admins import tenant_admins_or_none
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.auth_utils import require_platform_or_tenant_admin
from shared_utilities.events import publish_event
from shared_utilities.tenant_admins import Change, LastAdminError

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")
USERS_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
repository = TenantRepository(TABLE_NAME)
member_repository = MemberRepository(USERS_TABLE_NAME) if USERS_TABLE_NAME else None


def _get_tenant_or_404(tenant_id: str) -> Tenant:
    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")
    return tenant


def _require_member_read(tenant_id: str) -> None:
    """Dual-path read gate: platform.members:read OR tenant members:read (own tenant)."""
    require_platform_or_tenant_admin(
        get_current_context(),
        tenant_id,
        platform_scope="platform.members:read",
        tenant_scope="members:read",
    )


def _require_member_write(tenant_id: str) -> None:
    """Dual-path write gate: a platform admin may manage any
    tenant's members; a tenant admin may manage ONLY their own tenant's members."""
    require_platform_or_tenant_admin(
        get_current_context(),
        tenant_id,
        platform_scope="platform.members:write",
        tenant_scope="members:write",
    )


@app.post("/tenants/<tenant_id>/members")
@tracer.capture_method
def add_tenant_member(tenant_id: str):
    """Add a member to a tenant."""
    metrics.add_metric(name="AddTenantMember", unit=MetricUnit.Count, value=1)

    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_write(tenant_id)
    _get_tenant_or_404(tenant_id)
    request = parse_request_body(app, AddMemberRequest)

    # The users-list row goes into the same write, so the new member is listed
    # at once rather than after a read-repair a lagging index can hide.
    # Best-effort: an identity that cannot be read gives no row, as before.
    projection = member_projection(request.userId)
    # A duplicate raises MembershipExistsError (409 ALREADY_A_MEMBER).
    member = member_repository.add_member(
        tenant_id=tenant_id,
        user_id=request.userId,
        role=request.role,
        invited_by=get_current_context().user_id,
        projection=projection,
    )

    member_repository.set_active_tenant_if_absent(request.userId, tenant_id)

    publish_event(
        MemberAdded(
            tenant_id=tenant_id,
            user_id=request.userId,
            role=request.role,
            added_by=get_current_context().user_id,
        )
    )
    logger.info(
        "Member added to tenant",
        extra={"tenant_id": tenant_id, "user_id": request.userId, "role": request.role},
    )

    return json_response(
        TenantMemberResponse.from_domain(member).model_dump(mode="json", by_alias=True),
        status_code=201,
    )


@app.get("/tenants/<tenant_id>/members")
@tracer.capture_method
def list_tenant_members(
    tenant_id: str,
    page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
):
    """List members of a tenant."""
    metrics.add_metric(name="ListTenantMembers", unit=MetricUnit.Count, value=1)

    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_read(tenant_id)
    _get_tenant_or_404(tenant_id)

    members, next_cursor = member_repository.list_members(
        tenant_id=tenant_id,
        limit=page_size,
        cursor=cursor,
    )

    items = [
        TenantMemberResponse.from_domain(m).model_dump(mode="json", by_alias=True) for m in members
    ]
    return paginated_response(items, next_cursor=next_cursor, page_size=page_size)


def _guard_last_admin(tenant_id: str, change: Change, *, legacy: bool) -> None:
    """Refuse a change that would leave the tenant without an active admin.

    Admin is counted from every route (role, team, direct grant). Without the
    Permissions and Teams tables (local tests only) it falls back to counting
    active admin-role members; ``legacy`` says whether the change touches one.
    """
    admins = tenant_admins_or_none()
    if admins is not None:
        admins.guard(tenant_id, change)
    elif legacy and member_repository.count_admins(tenant_id) <= 1:
        raise LastAdminError(tenant_id)


@app.delete("/tenants/<tenant_id>/members/<user_id>")
@tracer.capture_method
def remove_tenant_member(tenant_id: str, user_id: str):
    """Remove a member from a tenant."""
    metrics.add_metric(name="RemoveTenantMember", unit=MetricUnit.Count, value=1)

    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_write(tenant_id)
    _get_tenant_or_404(tenant_id)

    member = member_repository.get_member(tenant_id, user_id)
    if not member:
        raise NotFoundError(f"User '{user_id}' is not a member of tenant '{tenant_id}'")

    _guard_last_admin(tenant_id, Change(member=user_id), legacy=member.role == "admin")

    # Removes the membership and, if it names this tenant, the active-tenant
    # pointer (cleared, never forced to "default"). The
    # pre-token path then resolves sole membership → auto-bind; 2+ → picker;
    # none → lobby.
    member_repository.remove_member(tenant_id, user_id)

    publish_event(
        MemberRemoved(
            tenant_id=tenant_id, user_id=user_id, removed_by=get_current_context().user_id
        )
    )

    logger.info(
        "Member removed from tenant",
        extra={"tenant_id": tenant_id, "user_id": user_id},
    )

    return no_content_response()


@app.patch("/tenants/<tenant_id>/members/<user_id>/role")
@tracer.capture_method
def update_tenant_member_role(tenant_id: str, user_id: str):
    """Update a member's role."""
    metrics.add_metric(name="UpdateTenantMemberRole", unit=MetricUnit.Count, value=1)

    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_write(tenant_id)
    _get_tenant_or_404(tenant_id)
    request = parse_request_body(app, UpdateMemberRoleRequest)

    current = member_repository.get_member(tenant_id, user_id)
    if not current:
        raise NotFoundError(f"User '{user_id}' is not a member of tenant '{tenant_id}'")

    if current.role != request.role:
        _guard_last_admin(
            tenant_id,
            Change(role_of=user_id),
            legacy=current.role == "admin" and request.role != "admin",
        )

    updated = member_repository.update_member_role(tenant_id, user_id, request.role)
    if not updated:
        raise NotFoundError("Membership not found")

    publish_event(
        MemberRoleUpdated(
            tenant_id=tenant_id,
            user_id=user_id,
            previous_role=str(current.role),
            new_role=request.role,
        )
    )
    logger.info(
        "Member role updated",
        extra={"tenant_id": tenant_id, "user_id": user_id, "role": request.role},
    )

    return json_response(
        TenantMemberResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )


@app.post("/tenants/<tenant_id>/members/<user_id>/suspend")
@tracer.capture_method
def suspend_tenant_member(tenant_id: str, user_id: str):
    """Suspend a membership: access to this tenant pauses, nothing is deleted.

    Per tenant, unlike disabling the account, so the person's other tenants are
    unaffected. Token minting refuses a suspended membership on the next refresh.
    """
    metrics.add_metric(name="SuspendTenantMember", unit=MetricUnit.Count, value=1)
    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_write(tenant_id)
    _get_tenant_or_404(tenant_id)
    actor = get_current_context().user_id
    if user_id == actor:
        return error_response(409, "SELF_TARGET", "You cannot suspend your own membership")

    member = member_repository.get_member(tenant_id, user_id)
    if not member:
        raise NotFoundError(f"User '{user_id}' is not a member of tenant '{tenant_id}'")
    _guard_last_admin(tenant_id, Change(member=user_id), legacy=member.role == "admin")

    updated = member_repository.set_member_status(
        tenant_id,
        user_id,
        MembershipStatus.SUSPENDED,
        expected={MembershipStatus.ACTIVE},
    )
    publish_event(MemberSuspended(tenant_id=tenant_id, user_id=user_id, suspended_by=actor))
    return json_response(
        TenantMemberResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )


@app.post("/tenants/<tenant_id>/members/<user_id>/reactivate")
@tracer.capture_method
def reactivate_tenant_member(tenant_id: str, user_id: str):
    """Reactivate a suspended membership."""
    metrics.add_metric(name="ReactivateTenantMember", unit=MetricUnit.Count, value=1)
    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    _require_member_write(tenant_id)
    _get_tenant_or_404(tenant_id)
    updated = member_repository.set_member_status(
        tenant_id,
        user_id,
        MembershipStatus.ACTIVE,
        expected={MembershipStatus.SUSPENDED},
    )
    publish_event(
        MemberReactivated(
            tenant_id=tenant_id, user_id=user_id, reactivated_by=get_current_context().user_id
        )
    )
    return json_response(
        TenantMemberResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )
