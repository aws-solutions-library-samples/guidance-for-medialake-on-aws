"""Tests for shared_utilities.auth_utils module.

Covers context-based auth functions (require_tenant_match, require_self_access,
require_admin) and claims-based auth functions (require_tenant_match_claims,
require_self_access_claims, has_permission, has_any_permission,
has_all_permissions, is_service_account, get_token_from_header).
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.auth_utils import (
    get_token_from_header,
    has_all_permissions,
    has_any_permission,
    has_permission,
    is_service_account,
    require_admin,
    require_self_access,
    require_self_access_claims,
    require_tenant_match,
    require_tenant_match_claims,
)
from shared_utilities.exceptions import ForbiddenError, TenantMismatchError
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_"
)
user_id_strategy = st.uuids().map(str)


# ---------------------------------------------------------------------------
# Tests: require_tenant_match (context-based)
# ---------------------------------------------------------------------------


class TestRequireTenantMatch:
    """Test context-based require_tenant_match."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_matching_tenant_passes(self) -> None:
        """No exception when tenants match."""
        set_request_context(RequestContext(tenant_id="tenant-abc"))
        require_tenant_match("tenant-abc")  # Should not raise

    def test_mismatched_tenant_raises(self) -> None:
        """TenantMismatchError when tenants don't match."""
        set_request_context(RequestContext(tenant_id="tenant-abc"))
        with pytest.raises(TenantMismatchError):
            require_tenant_match("tenant-xyz")

    def test_empty_tenant_in_context_passes(self) -> None:
        """Empty tenant_id in context does not raise (unauthenticated/background)."""
        set_request_context(RequestContext(tenant_id=""))
        require_tenant_match("any-tenant")  # Should not raise

    @settings(max_examples=50)
    @given(tenant_id=tenant_id_strategy)
    def test_property_same_tenant_never_raises(self, tenant_id: str) -> None:
        """Property: Matching tenant never raises."""
        set_request_context(RequestContext(tenant_id=tenant_id))
        require_tenant_match(tenant_id)  # Should not raise
        clear_request_context()


# ---------------------------------------------------------------------------
# Tests: require_self_access (context-based)
# ---------------------------------------------------------------------------


class TestRequireSelfAccess:
    """Test context-based require_self_access."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_same_user_passes(self) -> None:
        """No exception when user accesses own resources."""
        set_request_context(RequestContext(user_id="user-123"))
        require_self_access("user-123")  # Should not raise

    def test_admin_bypasses(self) -> None:
        """Admin users bypass the self-access check."""
        set_request_context(RequestContext(user_id="admin-1", is_admin=True))
        require_self_access("user-456")  # Should not raise

    def test_different_user_raises(self) -> None:
        """ForbiddenError when non-admin user accesses another user."""
        set_request_context(RequestContext(user_id="user-123", is_admin=False))
        with pytest.raises(ForbiddenError):
            require_self_access("user-456")

    def test_empty_user_id_passes(self) -> None:
        """Empty user_id in context does not raise (background processing)."""
        set_request_context(RequestContext(user_id=""))
        require_self_access("user-456")  # Should not raise

    @settings(max_examples=50)
    @given(user_id=user_id_strategy)
    def test_property_self_access_never_raises(self, user_id: str) -> None:
        """Property: A user accessing their own resources never raises."""
        set_request_context(RequestContext(user_id=user_id, is_admin=False))
        require_self_access(user_id)  # Should not raise
        clear_request_context()


# ---------------------------------------------------------------------------
# Tests: require_admin (context-based)
# ---------------------------------------------------------------------------


class TestRequireAdmin:
    """Test context-based require_admin."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_admin_passes(self) -> None:
        """No exception when user is admin."""
        set_request_context(RequestContext(is_admin=True))
        require_admin()  # Should not raise

    def test_non_admin_raises(self) -> None:
        """ForbiddenError when user is not admin."""
        set_request_context(RequestContext(is_admin=False))
        with pytest.raises(ForbiddenError, match="admin privileges required"):
            require_admin()

    def test_default_context_not_admin(self) -> None:
        """Default context (no setup) raises ForbiddenError."""
        with pytest.raises(ForbiddenError):
            require_admin()


# ---------------------------------------------------------------------------
# Tests: require_tenant_match_claims (claims-based)
# ---------------------------------------------------------------------------


class TestRequireTenantMatchClaims:
    """Test claims-based require_tenant_match_claims."""

    def test_matching_tenants_pass(self) -> None:
        """No exception when JWT tenant matches resource tenant."""
        require_tenant_match_claims("tenant-1", "tenant-1")  # Should not raise

    def test_mismatched_tenants_raise(self) -> None:
        """TenantMismatchError when tenants differ."""
        with pytest.raises(TenantMismatchError):
            require_tenant_match_claims("tenant-1", "tenant-2")

    @settings(max_examples=50)
    @given(tenant_id=tenant_id_strategy)
    def test_property_same_tenant_claims(self, tenant_id: str) -> None:
        """Property: Same JWT and resource tenant never raises."""
        require_tenant_match_claims(tenant_id, tenant_id)


# ---------------------------------------------------------------------------
# Tests: require_self_access_claims (claims-based)
# ---------------------------------------------------------------------------


class TestRequireSelfAccessClaims:
    """Test claims-based require_self_access_claims."""

    def test_same_user_passes(self) -> None:
        """No exception when JWT user matches target."""
        require_self_access_claims("user-1", "user-1")  # Should not raise

    def test_different_user_raises(self) -> None:
        """ForbiddenError when users differ and not admin."""
        with pytest.raises(ForbiddenError):
            require_self_access_claims("user-1", "user-2")

    def test_admin_bypasses(self) -> None:
        """Admin group membership allows cross-user access."""
        require_self_access_claims(
            "user-1",
            "user-2",
            user_groups=["admin"],
        )  # Should not raise

    def test_admins_group_bypasses(self) -> None:
        """'Admins' group membership allows cross-user access."""
        require_self_access_claims(
            "user-1",
            "user-2",
            user_groups=["PlatformAdministrators"],
        )  # Should not raise

    def test_allow_admin_false_disables_bypass(self) -> None:
        """Admin bypass disabled when allow_admin=False."""
        with pytest.raises(ForbiddenError):
            require_self_access_claims(
                "user-1",
                "user-2",
                allow_admin=False,
                user_groups=["admin"],
            )


# ---------------------------------------------------------------------------
# Tests: has_permission / has_any_permission / has_all_permissions
# ---------------------------------------------------------------------------


class TestClaimsPermissions:
    """Test claims-based permission checking functions."""

    def test_has_permission_true(self) -> None:
        """has_permission returns True when claim includes permission."""
        claims = {"custom:permissions": "asset:read,asset:write"}
        assert has_permission(claims, "asset:read") is True

    def test_has_permission_false(self) -> None:
        """has_permission returns False when claim lacks permission."""
        claims = {"custom:permissions": "asset:read"}
        assert has_permission(claims, "asset:write") is False

    def test_has_permission_empty_claims(self) -> None:
        """has_permission returns False with no permissions claim."""
        assert has_permission({}, "asset:read") is False

    def test_has_any_permission_true(self) -> None:
        """has_any_permission returns True when at least one matches."""
        claims = {"custom:permissions": "asset:read"}
        assert has_any_permission(claims, "asset:read", "asset:write") is True

    def test_has_any_permission_false(self) -> None:
        """has_any_permission returns False when none match."""
        claims = {"custom:permissions": "asset:read"}
        assert has_any_permission(claims, "user:create", "user:delete") is False

    def test_has_all_permissions_true(self) -> None:
        """has_all_permissions returns True when all match."""
        claims = {"custom:permissions": "asset:read,asset:write,asset:delete"}
        assert has_all_permissions(claims, "asset:read", "asset:write") is True

    def test_has_all_permissions_false(self) -> None:
        """has_all_permissions returns False when some missing."""
        claims = {"custom:permissions": "asset:read"}
        assert has_all_permissions(claims, "asset:read", "asset:write") is False


# ---------------------------------------------------------------------------
# Tests: is_service_account
# ---------------------------------------------------------------------------


class TestIsServiceAccount:
    """Test is_service_account detection."""

    def test_access_token_without_email(self) -> None:
        """Detects service account from access token without email."""
        claims = {"token_use": "access"}
        assert is_service_account(claims) is True

    def test_access_token_with_email(self) -> None:
        """Not a service account if email is present."""
        claims = {"token_use": "access", "email": "user@example.com"}
        assert is_service_account(claims) is False

    def test_custom_marker(self) -> None:
        """Detects service account from custom marker claim."""
        claims = {"custom:is_service_account": "true"}
        assert is_service_account(claims) is True

    def test_regular_user_token(self) -> None:
        """Regular user token is not a service account."""
        claims = {"token_use": "id", "email": "user@example.com", "sub": "user-1"}
        assert is_service_account(claims) is False


# ---------------------------------------------------------------------------
# Tests: get_token_from_header
# ---------------------------------------------------------------------------


class TestGetTokenFromHeader:
    """Test Bearer token extraction from headers."""

    def test_extracts_bearer_token(self) -> None:
        """Extracts token from standard Authorization header."""
        headers = {"Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.test"}
        assert get_token_from_header(headers) == "eyJhbGciOiJSUzI1NiJ9.test"

    def test_lowercase_authorization(self) -> None:
        """Handles lowercase 'authorization' header."""
        headers = {"authorization": "Bearer my-token"}
        assert get_token_from_header(headers) == "my-token"

    def test_no_authorization_header(self) -> None:
        """Returns None when no Authorization header present."""
        assert get_token_from_header({}) is None

    def test_non_bearer_scheme(self) -> None:
        """Returns None for non-Bearer auth schemes."""
        headers = {"Authorization": "Basic dXNlcjpwYXNz"}
        assert get_token_from_header(headers) is None

    def test_empty_authorization(self) -> None:
        """Returns None for empty Authorization header."""
        headers = {"Authorization": ""}
        assert get_token_from_header(headers) is None
