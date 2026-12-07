"""Tenant domain services — pure Python, no AWS imports.

Orchestrates tenant lifecycle operations and business rules.
"""

from .models import MemberRole, Tenant, TenantStatus
from .validation import validate_tenant_name


def can_delete_tenant(tenant: Tenant) -> bool:
    """Check if a tenant can be deleted.

    Default tenants cannot be deleted.
    """
    return not tenant.is_default


def can_deactivate_tenant(tenant: Tenant) -> bool:
    """Check if a tenant can be deactivated.

    Only active tenants can be deactivated. Default tenants cannot be deactivated.
    """
    return tenant.status == TenantStatus.ACTIVE and not tenant.is_default


def can_reactivate_tenant(tenant: Tenant) -> bool:
    """Check if a tenant can be reactivated.

    Inactive OR suspended tenants can be reactivated back to active — both are
    valid ``→ ACTIVE`` edges in VALID_STATUS_TRANSITIONS. The default
    tenant is always active and never reaches either state.
    """
    return tenant.status in (TenantStatus.INACTIVE, TenantStatus.SUSPENDED)


def can_suspend_tenant(tenant: Tenant) -> bool:
    """Check if a tenant can be suspended.

    Only active tenants can be suspended, and the default tenant can never be
    suspended (always-a-tenant). Mirrors ``can_deactivate_tenant`` — the
    difference is the target state (``suspended`` vs ``inactive``).
    """
    return tenant.status == TenantStatus.ACTIVE and not tenant.is_default


def validate_member_role(role: str) -> bool:
    """Check if a role string is a valid member role."""
    try:
        MemberRole(role)
        return True
    except ValueError:
        return False


def is_valid_tenant_creation(name: str, tenant_id: str) -> list[str]:
    """Validate tenant creation inputs. Returns list of error messages."""
    errors: list[str] = []
    name_errors = validate_tenant_name(name)
    if name_errors:
        errors.extend(name_errors)
    if len(tenant_id) < 2:
        errors.append("Tenant ID must be at least 2 characters")
    if len(tenant_id) > 50:
        errors.append("Tenant ID must be at most 50 characters")
    return errors
