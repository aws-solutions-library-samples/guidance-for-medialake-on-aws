"""Tests for shared_utilities.auth_utils — P1 security-critical module.

Covers: tenant match, self-access, service account detection, permission checks,
and token extraction.
"""

import pytest
from shared_utilities.auth_utils import (
    get_token_from_header,
    has_all_permissions,
    has_any_permission,
    has_permission,
    is_service_account,
    require_self_access,
    require_tenant_match,
)
from shared_utilities.exceptions import ForbiddenError, TenantMismatchError

# ---------------------------------------------------------------------------
# require_tenant_match
# ---------------------------------------------------------------------------


class TestRequireTenantMatch:
    def test_matching_tenants_passes(self):
        require_tenant_match("tenant-1", "tenant-1")  # should not raise

    def test_mismatched_tenants_raises(self):
        with pytest.raises(TenantMismatchError):
            require_tenant_match("tenant-1", "tenant-2")

    def test_empty_tenants_match(self):
        require_tenant_match("", "")  # both empty — technically equal


# ---------------------------------------------------------------------------
# require_self_access
# ---------------------------------------------------------------------------


class TestRequireSelfAccess:
    def test_same_user_allowed(self):
        require_self_access("user-1", "user-1")

    def test_different_user_denied(self):
        with pytest.raises(ForbiddenError):
            require_self_access("user-1", "user-2")

    def test_tenant_admin_scope_bypasses(self):
        require_self_access("user-1", "user-2", allow_admin=True, user_permissions=["*:*"])

    def test_admin_disabled(self):
        with pytest.raises(ForbiddenError):
            require_self_access("user-1", "user-2", allow_admin=False, user_permissions=["*:*"])

    def test_no_permissions_provided(self):
        with pytest.raises(ForbiddenError):
            require_self_access("user-1", "user-2", user_permissions=None)

    def test_narrower_scopes_are_not_admin(self):
        with pytest.raises(ForbiddenError):
            require_self_access("user-1", "user-2", user_permissions=["users:read"])

    def test_an_admin_sounding_team_name_grants_nothing(self):
        """``Admins`` / ``PlatformAdministrators`` are team names, not authority."""
        with pytest.raises(TypeError):
            require_self_access("user-1", "user-2", user_groups=["Admins"])  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# has_permission / has_any_permission / has_all_permissions
# ---------------------------------------------------------------------------


class TestPermissionChecks:
    """These helpers delegate to the ``permission_granted`` matcher, so they use
    the ``resource:action`` grammar, honor wildcards, and enforce the platform
    carve-out."""

    def test_has_permission_present(self):
        claims = {"custom:permissions": "assets:read,assets:write,assets:delete"}
        assert has_permission(claims, "assets:write") is True

    def test_has_permission_absent(self):
        claims = {"custom:permissions": "assets:read,assets:write"}
        assert has_permission(claims, "assets:delete") is False

    def test_has_permission_empty_claims(self):
        assert has_permission({}, "assets:read") is False

    def test_tenant_wildcard_grants_tenant_not_platform(self):
        """A tenant ``*:*`` grants tenant scopes but never ``platform.*``."""
        claims = {"custom:permissions": "*:*"}
        assert has_permission(claims, "assets:read") is True
        assert has_permission(claims, "platform.tenants:create") is False
        assert has_any_permission(claims, "platform.members:write") is False

    def test_explicit_platform_grant_permits_platform(self):
        claims = {"custom:permissions": "*:*,platform.*:*"}
        assert has_permission(claims, "platform.tenants:create") is True

    def test_has_any_permission_one_match(self):
        claims = {"custom:permissions": "assets:read,assets:write"}
        assert has_any_permission(claims, "assets:write", "users:create") is True

    def test_has_any_permission_no_match(self):
        claims = {"custom:permissions": "assets:read"}
        assert has_any_permission(claims, "assets:write", "users:create") is False

    def test_has_all_permissions_all_present(self):
        claims = {"custom:permissions": "assets:read,assets:write,assets:delete"}
        assert has_all_permissions(claims, "assets:read", "assets:write") is True

    def test_has_all_permissions_partial(self):
        claims = {"custom:permissions": "assets:read"}
        assert has_all_permissions(claims, "assets:read", "assets:write") is False


# ---------------------------------------------------------------------------
# is_service_account
# ---------------------------------------------------------------------------


class TestIsServiceAccount:
    def test_client_credentials_no_email(self):
        claims = {"token_use": "access"}
        assert is_service_account(claims) is True

    def test_user_token_with_email(self):
        claims = {"token_use": "access", "email": "user@example.com"}
        assert is_service_account(claims) is False

    def test_custom_marker(self):
        claims = {"custom:is_service_account": "true"}
        assert is_service_account(claims) is True

    def test_regular_user(self):
        claims = {"token_use": "id", "email": "user@example.com"}
        assert is_service_account(claims) is False


# ---------------------------------------------------------------------------
# get_token_from_header
# ---------------------------------------------------------------------------


class TestGetTokenFromHeader:
    def test_bearer_token(self):
        headers = {"Authorization": "Bearer abc123"}
        assert get_token_from_header(headers) == "abc123"

    def test_lowercase_header(self):
        headers = {"authorization": "Bearer xyz"}
        assert get_token_from_header(headers) == "xyz"

    def test_no_auth_header(self):
        assert get_token_from_header({}) is None

    def test_non_bearer_scheme(self):
        headers = {"Authorization": "Basic dXNlcjpwYXNz"}
        assert get_token_from_header(headers) is None
