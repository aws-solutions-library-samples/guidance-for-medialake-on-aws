"""Tests for shared_utilities.request_context module.

Covers RequestContext creation, contextvars round-trip (set/get/clear),
permission checks, group membership, and access control helpers.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities import get_current_context
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    get_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_"
)
user_id_strategy = st.uuids().map(str)
group_strategy = st.lists(
    st.text(
        min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    ),
    min_size=0,
    max_size=5,
)
permission_strategy = st.lists(
    st.from_regex(r"^[a-z]+:[a-z]+$", fullmatch=True),
    min_size=0,
    max_size=5,
)


class TestRequestContextCreation:
    """Test RequestContext dataclass creation and defaults."""

    def test_default_values(self) -> None:
        """RequestContext has sensible defaults for all fields."""
        ctx = RequestContext()
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""
        assert ctx.email == ""
        assert ctx.correlation_id == ""
        assert ctx.request_id == ""
        assert ctx.teams == []
        assert ctx.permissions == []
        assert ctx.is_admin is False
        assert ctx.source_ip == ""
        assert ctx.user_agent == ""
        assert ctx.environment == ""
        assert ctx.raw_claims == {}
        # Principal identity defaults to the human/user path.
        assert ctx.principal_type == "user"
        assert ctx.principal_id == ""
        assert ctx.is_service is False

    def test_creation_with_all_fields(self) -> None:
        """RequestContext can be created with all fields populated."""
        ctx = RequestContext(
            tenant_id="tenant-123",
            user_id="user-456",
            email="user@example.com",
            correlation_id="corr-789",
            request_id="req-abc",
            teams=["admin", "editors"],
            permissions=["asset:read", "asset:write"],
            is_admin=True,
            source_ip="192.168.1.1",
            user_agent="TestAgent/1.0",
            environment="dev",
            raw_claims={"sub": "user-456"},
        )
        assert ctx.tenant_id == "tenant-123"
        assert ctx.user_id == "user-456"
        assert ctx.email == "user@example.com"
        assert ctx.correlation_id == "corr-789"
        assert ctx.request_id == "req-abc"
        assert ctx.teams == ["admin", "editors"]
        assert ctx.permissions == ["asset:read", "asset:write"]
        assert ctx.is_admin is True
        assert ctx.source_ip == "192.168.1.1"
        assert ctx.user_agent == "TestAgent/1.0"
        assert ctx.environment == "dev"
        assert ctx.raw_claims == {"sub": "user-456"}

    @settings(max_examples=50)
    @given(
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_property_fields_stored_correctly(self, tenant_id: str, user_id: str) -> None:
        """Property: Any tenant_id and user_id are stored without modification."""
        ctx = RequestContext(tenant_id=tenant_id, user_id=user_id)
        assert ctx.tenant_id == tenant_id
        assert ctx.user_id == user_id


class TestPrincipalIdentity:
    """Principal type/id fields and is_service helper."""

    def test_service_principal(self) -> None:
        ctx = RequestContext(principal_type="service", principal_id="groups-service")
        assert ctx.principal_type == "service"
        assert ctx.principal_id == "groups-service"
        assert ctx.is_service is True

    def test_user_principal_is_not_service(self) -> None:
        ctx = RequestContext(principal_type="user", principal_id="u-1")
        assert ctx.is_service is False

    def test_default_is_user(self) -> None:
        """A context built with no principal fields is a user (back-compat)."""
        ctx = RequestContext(tenant_id="t-1", user_id="u-1")
        assert ctx.principal_type == "user"
        assert ctx.is_service is False


class TestContextVarsRoundTrip:
    """Test set_request_context / get_request_context / clear_request_context."""

    def setup_method(self) -> None:
        """Ensure clean context before each test."""
        clear_request_context()

    def teardown_method(self) -> None:
        """Clean up context after each test."""
        clear_request_context()

    def test_get_returns_empty_context_when_not_set(self) -> None:
        """get_request_context returns an empty RequestContext when unset."""
        ctx = get_request_context()
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""
        assert ctx.is_admin is False

    def test_get_current_context_alias(self) -> None:
        """get_current_context is an alias for get_request_context."""
        assert get_current_context is get_request_context

    def test_set_and_get_round_trip(self) -> None:
        """set_request_context followed by get_request_context returns same object."""
        original = RequestContext(
            tenant_id="tenant-abc",
            user_id="user-xyz",
            correlation_id="corr-123",
        )
        set_request_context(original)
        retrieved = get_request_context()
        assert retrieved is original
        assert retrieved.tenant_id == "tenant-abc"
        assert retrieved.user_id == "user-xyz"
        assert retrieved.correlation_id == "corr-123"

    def test_clear_context_resets_to_empty(self) -> None:
        """clear_request_context causes get to return empty context."""
        set_request_context(RequestContext(tenant_id="tenant-123", user_id="user-456"))
        clear_request_context()
        ctx = get_request_context()
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""

    def test_set_replaces_previous_context(self) -> None:
        """Setting a new context replaces the old one."""
        first = RequestContext(tenant_id="first")
        second = RequestContext(tenant_id="second")
        set_request_context(first)
        assert get_request_context().tenant_id == "first"
        set_request_context(second)
        assert get_request_context().tenant_id == "second"


class TestPermissionChecks:
    """Test has_permission, has_any_permission, has_all_permissions."""

    def test_has_permission_true(self) -> None:
        """has_permission returns True when user has the permission."""
        ctx = RequestContext(permissions=["asset:read", "asset:write"])
        assert ctx.has_permission("asset:read") is True

    def test_has_permission_false(self) -> None:
        """has_permission returns False when user lacks the permission."""
        ctx = RequestContext(permissions=["asset:read"])
        assert ctx.has_permission("asset:delete") is False

    def test_has_permission_no_admin_bypass(self) -> None:
        """is_admin deliberately does NOT bypass scope checks (a carve-out):
        authority comes only from the token's permission scopes, so wildcard
        semantics and the platform carve-out are honored consistently."""
        ctx = RequestContext(is_admin=True, permissions=[])
        assert ctx.has_permission("any:permission") is False
        # The equivalent authority comes from an explicit wildcard scope.
        ctx = RequestContext(is_admin=True, permissions=["*:*"])
        assert ctx.has_permission("any:permission") is True

    def test_has_any_permission_true(self) -> None:
        """has_any_permission returns True when at least one matches."""
        ctx = RequestContext(permissions=["asset:read"])
        assert ctx.has_any_permission("asset:read", "asset:write") is True

    def test_has_any_permission_false(self) -> None:
        """has_any_permission returns False when none match."""
        ctx = RequestContext(permissions=["asset:read"])
        assert ctx.has_any_permission("user:create", "user:delete") is False

    def test_has_any_permission_no_admin_bypass(self) -> None:
        """is_admin does not bypass has_any_permission (carve-out)."""
        ctx = RequestContext(is_admin=True, permissions=[])
        assert ctx.has_any_permission("any:perm") is False
        ctx = RequestContext(is_admin=True, permissions=["*:*"])
        assert ctx.has_any_permission("any:perm") is True

    def test_has_all_permissions_true(self) -> None:
        """has_all_permissions returns True when all match."""
        ctx = RequestContext(permissions=["asset:read", "asset:write", "asset:delete"])
        assert ctx.has_all_permissions("asset:read", "asset:write") is True

    def test_has_all_permissions_false(self) -> None:
        """has_all_permissions returns False when some are missing."""
        ctx = RequestContext(permissions=["asset:read"])
        assert ctx.has_all_permissions("asset:read", "asset:write") is False

    def test_has_all_permissions_no_admin_bypass(self) -> None:
        """is_admin does not bypass has_all_permissions (carve-out)."""
        ctx = RequestContext(is_admin=True, permissions=[])
        assert ctx.has_all_permissions("a:b", "c:d") is False
        ctx = RequestContext(is_admin=True, permissions=["*:*"])
        assert ctx.has_all_permissions("a:b", "c:d") is True


class TestGroupMembership:
    """Test is_in_team."""

    def test_is_in_team_true(self) -> None:
        ctx = RequestContext(teams=["editors", "viewers"])
        assert ctx.is_in_team("editors") is True

    def test_is_in_team_false(self) -> None:
        ctx = RequestContext(teams=["viewers"])
        assert ctx.is_in_team("admins") is False


class TestAccessControl:
    """Test can_access_user and can_access_tenant."""

    def test_can_access_user_self(self) -> None:
        """Users can access their own resources."""
        ctx = RequestContext(user_id="user-123")
        assert ctx.can_access_user("user-123") is True

    def test_can_access_user_other_denied(self) -> None:
        """Regular users cannot access other users' resources."""
        ctx = RequestContext(user_id="user-123", is_admin=False)
        assert ctx.can_access_user("user-456") is False

    def test_can_access_user_admin_bypass(self) -> None:
        """Admin users can access any user's resources."""
        ctx = RequestContext(user_id="admin-1", is_admin=True)
        assert ctx.can_access_user("user-456") is True

    def test_can_access_tenant_match(self) -> None:
        """can_access_tenant returns True when tenant matches."""
        ctx = RequestContext(tenant_id="tenant-abc")
        assert ctx.can_access_tenant("tenant-abc") is True

    def test_can_access_tenant_mismatch(self) -> None:
        """can_access_tenant returns False when tenant doesn't match."""
        ctx = RequestContext(tenant_id="tenant-abc")
        assert ctx.can_access_tenant("tenant-xyz") is False

    @settings(max_examples=50)
    @given(user_id=user_id_strategy)
    def test_property_self_access_always_allowed(self, user_id: str) -> None:
        """Property: A user can always access their own resources."""
        ctx = RequestContext(user_id=user_id, is_admin=False)
        assert ctx.can_access_user(user_id) is True
