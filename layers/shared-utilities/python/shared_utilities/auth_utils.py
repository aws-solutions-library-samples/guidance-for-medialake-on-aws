"""Authentication and authorization utilities for Media Lake Lambda functions.

Provides tenant isolation, RBAC checks, and self-access enforcement
that go beyond simple JWT extraction (which lives in api_helpers).

Usage:
    from shared_utilities.auth_utils import require_tenant_match, require_self_access

    require_tenant_match(ctx.tenant_id, resource_tenant_id)
    require_self_access(ctx.user_id, target_user_id)
"""

from typing import Any

from shared_utilities.exceptions import ForbiddenError, TenantMismatchError
from shared_utilities.permissions import permission_granted


def require_tenant_match(jwt_tenant_id: str, resource_tenant_id: str) -> None:
    """Verify JWT tenant matches the resource tenant.

    Args:
        jwt_tenant_id: Tenant ID from JWT claims.
        resource_tenant_id: Tenant ID of the resource being accessed.

    Raises:
        TenantMismatchError: If tenants don't match.
    """
    if jwt_tenant_id != resource_tenant_id:
        raise TenantMismatchError(
            f"Access denied: tenant '{jwt_tenant_id}' cannot access "
            f"resources belonging to tenant '{resource_tenant_id}'"
        )


def require_self_access(
    jwt_user_id: str,
    target_user_id: str,
    *,
    allow_admin: bool = True,
    user_permissions: list[str] | None = None,
) -> None:
    """Verify the caller can access the target user's resources.

    Regular users can only access their own resources. A tenant admin (the
    caller's scopes grant ``*:*``) can access any user's resources in their
    tenant. Team or group names are never authority: they are just names.

    Args:
        jwt_user_id: User ID from JWT sub claim.
        target_user_id: User ID of the resource owner.
        allow_admin: Whether a tenant admin bypasses the check.
        user_permissions: Caller's scopes (``ctx.permissions``).

    Raises:
        ForbiddenError: If access is denied.
    """
    if jwt_user_id == target_user_id:
        return

    if allow_admin and user_permissions and permission_granted(user_permissions, "*:*"):
        return

    raise ForbiddenError("Access denied: cannot access another user's resources")


def require_platform_or_tenant_admin(
    ctx: Any,
    path_tenant_id: str,
    *,
    platform_scope: str,
    tenant_scope: str,
) -> None:
    """Dual-path gate for tenant-membership routes.

    Admits the caller when EITHER:

    * they hold the **platform** scope (e.g. ``platform.members:write``) — a
      platform admin managing membership across any tenant; OR
    * they hold the **tenant** scope (e.g. ``members:write``, which a tenant
      ``*:*`` satisfies) **AND** the path tenant equals their active tenant
      (``ctx.tenant_id``) — a tenant admin managing their OWN tenant only.

    Both checks go through ``ctx.has_permission`` → the shared
    ``permission_granted`` matcher, so the platform carve-out is honored: a
    tenant ``*:*`` never satisfies the platform scope, and the tenant-scope
    branch is additionally fenced to the caller's own tenant. There is no role
    claim; authority is carried entirely as scopes in ``custom:permissions``.

    Raises:
        ForbiddenError: if neither path is satisfied.
    """
    # Platform path: cross-tenant authority, no tenant fence.
    if ctx.has_permission(platform_scope):
        return

    # Tenant-admin path: tenant-scoped authority, fenced to the caller's tenant.
    caller_tenant = getattr(ctx, "tenant_id", None)
    if caller_tenant and caller_tenant == path_tenant_id and ctx.has_permission(tenant_scope):
        return

    raise ForbiddenError(
        "Membership management requires platform authority "
        f"({platform_scope}) or tenant-admin authority ({tenant_scope}) "
        "within your own tenant"
    )


def has_permission(claims: dict[str, Any], permission: str) -> bool:
    """Check if JWT claims include a specific permission.

    Delegates to the single ``permission_granted`` matcher so wildcard grants
    (``*:*``, ``{resource}:*``, ``*:{action}``, ``resource.*`` hierarchy) and
    the **platform carve-out** are honored — a bare membership test neither
    honored wildcards nor the carve-out. There is intentionally NO
    ``if "*:*": return True`` shortcut.

    Args:
        claims: JWT claims dictionary.
        permission: Permission string to check.

    Returns:
        True if the user's scopes grant the permission per the matcher.
    """
    permissions = _extract_permissions(claims)
    return permission_granted(permissions, permission)


def has_any_permission(claims: dict[str, Any], *permissions: str) -> bool:
    """Check if JWT claims include any of the specified permissions.

    Delegates each check to the ``permission_granted`` matcher (see
    :func:`has_permission`), honoring wildcards and the platform carve-out.

    Args:
        claims: JWT claims dictionary.
        *permissions: Permission strings to check.

    Returns:
        True if the user's scopes grant at least one of the permissions.
    """
    user_permissions = _extract_permissions(claims)
    return any(permission_granted(user_permissions, p) for p in permissions)


def has_all_permissions(claims: dict[str, Any], *permissions: str) -> bool:
    """Check if JWT claims include all of the specified permissions.

    Delegates each check to the ``permission_granted`` matcher (see
    :func:`has_permission`), honoring wildcards and the platform carve-out.

    Args:
        claims: JWT claims dictionary.
        *permissions: Permission strings to check.

    Returns:
        True if the user's scopes grant all of the permissions.
    """
    user_permissions = _extract_permissions(claims)
    return all(permission_granted(user_permissions, p) for p in permissions)


def is_service_account(claims: dict[str, Any]) -> bool:
    """Detect if the caller is a machine-to-machine service account.

    Service accounts typically have a specific token_use or client_id
    pattern that distinguishes them from user tokens.

    Args:
        claims: JWT claims dictionary.

    Returns:
        True if the token appears to be from a service account.
    """
    # Cognito client_credentials grant sets token_use to "access"
    # and doesn't include a "sub" that matches a user
    token_use = claims.get("token_use", "")
    if token_use == "access" and not claims.get("email"):
        return True

    # Check for custom service account marker
    return claims.get("custom:is_service_account") == "true"


def get_token_from_header(headers: dict[str, Any]) -> str | None:
    """Extract Bearer token from Authorization header.

    Useful for forwarding tokens to downstream services.

    Args:
        headers: Request headers dictionary.

    Returns:
        Token string without "Bearer " prefix, or None.
    """
    auth = headers.get("Authorization") or headers.get("authorization") or ""
    if auth.startswith("Bearer "):
        return auth[7:]
    return None


def _extract_permissions(claims: dict[str, Any]) -> set[str]:
    """Extract permissions set from JWT claims."""
    raw = claims.get("custom:permissions", "")
    if not raw:
        return set()
    return {p.strip() for p in raw.split(",") if p.strip()}
