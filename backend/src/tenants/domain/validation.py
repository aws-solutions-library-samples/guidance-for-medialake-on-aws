"""Tenant domain validation — pure Python, no AWS imports."""

import re

from .models import TenantStatus

VALID_STATUS_TRANSITIONS: dict[TenantStatus, list[TenantStatus]] = {
    TenantStatus.PROVISIONING: [TenantStatus.ACTIVE, TenantStatus.INACTIVE],
    TenantStatus.ACTIVE: [TenantStatus.INACTIVE, TenantStatus.SUSPENDED, TenantStatus.DELETED],
    TenantStatus.INACTIVE: [TenantStatus.ACTIVE, TenantStatus.DELETED],
    TenantStatus.SUSPENDED: [TenantStatus.ACTIVE, TenantStatus.DELETED],
    TenantStatus.DELETED: [],
}

TENANT_NAME_MIN_LENGTH = 2
TENANT_NAME_MAX_LENGTH = 100
TENANT_ID_PATTERN = re.compile(r"^[a-z0-9-]+$")

#: Partition ids the platform reserves and no tenant may ever hold. ``SYSTEM``
#: owns the shipped template library and ``PLATFORM`` owns deployment-authored
#: platform-scope content; both are addressed as ``TENANT#{id}`` on the same
#: tables as real tenants, so a tenant provisioned under either id would read
#: and write shared content as if it owned it. Compared case-insensitively
#: because the partition id is, and ``system`` differs from ``SYSTEM`` only in
#: case.
RESERVED_TENANT_IDS = frozenset({"system", "platform"})


def validate_tenant_name(name: str) -> list[str]:
    """Validate a tenant name. Returns list of error messages (empty if valid)."""
    errors: list[str] = []
    if len(name) < TENANT_NAME_MIN_LENGTH:
        errors.append(f"Tenant name must be at least {TENANT_NAME_MIN_LENGTH} characters")
    if len(name) > TENANT_NAME_MAX_LENGTH:
        errors.append(f"Tenant name must be at most {TENANT_NAME_MAX_LENGTH} characters")
    stripped = name.strip()
    if stripped != name:
        errors.append("Tenant name must not have leading or trailing whitespace")
    return errors


def validate_tenant_id(tenant_id: str) -> list[str]:
    """Validate a tenant ID format. Returns list of error messages."""
    errors: list[str] = []
    if len(tenant_id) < 2:
        errors.append("Tenant ID must be at least 2 characters")
    if len(tenant_id) > 50:
        errors.append("Tenant ID must be at most 50 characters")
    if not TENANT_ID_PATTERN.match(tenant_id):
        errors.append("Tenant ID must contain only lowercase letters, numbers, and hyphens")
    if is_reserved_tenant_id(tenant_id):
        errors.append(f"Tenant ID '{tenant_id}' is reserved by the platform")
    return errors


def is_reserved_tenant_id(tenant_id: str | None) -> bool:
    """Whether ``tenant_id`` names a reserved platform partition, in any casing."""
    return (tenant_id or "").strip().lower() in RESERVED_TENANT_IDS


def validate_tenant_status_transition(current: TenantStatus, target: TenantStatus) -> bool:
    """Check if a tenant status transition is allowed.

    Args:
        current: The current tenant status.
        target: The desired target status.

    Returns:
        True if the transition is valid, False otherwise.
    """
    return target in VALID_STATUS_TRANSITIONS.get(current, [])


def validate_limits(
    max_users: int | None = None,
    max_storage_gb: int | None = None,
    max_assets: int | None = None,
    max_collections: int | None = None,
) -> list[str]:
    """Validate tenant limit values. Returns list of error messages."""
    errors: list[str] = []
    if max_users is not None and (max_users < 1 or max_users > 10000):
        errors.append("maxUsers must be between 1 and 10000")
    if max_storage_gb is not None and (max_storage_gb < 1 or max_storage_gb > 100000):
        errors.append("maxStorageGb must be between 1 and 100000")
    if max_assets is not None and (max_assets < 1 or max_assets > 10000000):
        errors.append("maxAssets must be between 1 and 10000000")
    if max_collections is not None and (max_collections < 1 or max_collections > 100000):
        errors.append("maxCollections must be between 1 and 100000")
    return errors


def validate_hex_color(color: str | None) -> list[str]:
    """Validate a hex color string. Returns list of error messages."""
    errors: list[str] = []
    if color is not None and not re.match(r"^#[0-9A-Fa-f]{6}$", color):
        errors.append("Invalid hex color format. Expected #RRGGBB")
    return errors
