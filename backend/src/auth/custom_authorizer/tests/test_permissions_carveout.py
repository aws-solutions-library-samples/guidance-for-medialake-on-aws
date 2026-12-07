"""Tests for the unified permission matcher and the platform carve-out.

The carve-out is the security linchpin of the two-plane model: a tenant
wildcard (``*:*`` / global ``*``) must NOT grant any ``platform.*`` scope.
"""

from permissions import normalize_scopes, permission_granted


class TestTenantWildcardCarveOut:
    """`*:*` grants tenant scopes but never platform scopes."""

    def test_star_grants_tenant_scope(self):
        assert permission_granted({"*:*"}, "assets:read") is True

    def test_star_grants_dotted_tenant_scope(self):
        assert permission_granted({"*:*"}, "teams.members:add") is True

    def test_star_does_not_grant_platform_scope(self):
        # The core invariant (correctness property P2).
        assert permission_granted({"*:*"}, "platform.tenants:create") is False
        assert permission_granted({"*:*"}, "platform.members:write") is False
        assert permission_granted({"*:*"}, "platform.tenants:read") is False

    def test_tenant_star_does_not_reach_tenant_lifecycle_scopes(self):
        # AC #3: a tenant admin holding tenant-global *:* must NOT be
        # able to perform any tenant lifecycle/CRUD op — those are platform.*.
        # This locks the carve-out for every scope the /tenants/* routes require
        # (create/read/update/delete + members:write).
        for scope in (
            "platform.tenants:create",
            "platform.tenants:read",
            "platform.tenants:update",
            "platform.tenants:delete",
            "platform.members:write",
        ):
            assert permission_granted({"*:*"}, scope) is False

    def test_bare_global_resource_wildcard_does_not_grant_platform(self):
        # A "*" resource wildcard with an explicit action is still carved out.
        assert permission_granted({"*:create"}, "platform.tenants:create") is False


class TestExplicitPlatformGrants:
    """Platform scopes are granted only by explicit platform-prefixed grants."""

    def test_whole_plane_wildcard(self):
        assert permission_granted({"platform.*:*"}, "platform.tenants:create") is True
        assert permission_granted({"platform.*:*"}, "platform.members:write") is True

    def test_module_wildcard_grants_its_module(self):
        assert permission_granted({"platform.tenants:*"}, "platform.tenants:create") is True
        assert permission_granted({"platform.tenants:*"}, "platform.tenants:delete") is True

    def test_module_wildcard_does_not_cross_modules(self):
        assert permission_granted({"platform.tenants:*"}, "platform.members:write") is False

    def test_exact_platform_scope(self):
        assert permission_granted({"platform.members:write"}, "platform.members:write") is True

    def test_wrong_action_denied(self):
        assert permission_granted({"platform.tenants:read"}, "platform.tenants:create") is False

    def test_platform_admin_combo_token(self):
        # The bootstrap admin holds both tenant *:* and platform.*:*.
        scopes = {"*:*", "platform.*:*"}
        assert permission_granted(scopes, "assets:read") is True
        assert permission_granted(scopes, "platform.tenants:create") is True


class TestTenantHierarchyUnchanged:
    """Non-platform matching behaves exactly as before the carve-out."""

    def test_resource_hierarchy_wildcard(self):
        assert permission_granted({"teams.*:*"}, "teams.members:add") is True

    def test_action_wildcard_on_resource(self):
        assert permission_granted({"assets:*"}, "assets:read") is True

    def test_exact_match(self):
        assert permission_granted({"assets:read"}, "assets:read") is True

    def test_no_match(self):
        assert permission_granted({"assets:read"}, "collections:read") is False


class TestMalformedInputs:
    def test_empty_required_denied(self):
        assert permission_granted({"*:*"}, "") is False

    def test_required_without_colon_denied(self):
        assert permission_granted({"*:*"}, "assets") is False

    def test_empty_scopes_denied(self):
        assert permission_granted(set(), "assets:read") is False

    def test_malformed_scope_ignored(self):
        assert permission_granted({"garbage", "assets:read"}, "assets:read") is True


class TestVerticalActionWildcard:
    """`*:action` (action/vertical axis) grants that action on every tenant resource."""

    def test_star_read_grants_resource_read(self):
        assert permission_granted({"*:read"}, "assets:read") is True
        assert permission_granted({"*:read"}, "collections.members:read") is True

    def test_star_read_does_not_grant_other_actions(self):
        assert permission_granted({"*:read"}, "assets:create") is False

    def test_star_action_does_not_grant_platform(self):
        # The carve-out: *:read is a global wildcard, so it must not reach platform.
        assert permission_granted({"*:read"}, "platform.tenants:read") is False


class TestNormalizeScopes:
    """normalize_scopes collapses redundant scopes under wildcards (lossless)."""

    def test_full_collapse_to_star(self):
        assert normalize_scopes({"*:*", "assets:read", "teams:list", "collections:*"}) == ["*:*"]

    def test_resource_axis_collapse(self):
        # assets:* absorbs the enumerated assets actions.
        assert normalize_scopes({"assets:*", "assets:read", "assets:create"}) == ["assets:*"]

    def test_vertical_axis_collapse(self):
        # *:read absorbs per-resource reads; assets:create survives.
        assert normalize_scopes({"*:read", "assets:read", "teams:read", "assets:create"}) == [
            "*:read",
            "assets:create",
        ]

    def test_platform_preserved_under_star(self):
        # *:* does NOT absorb platform scopes (carve-out), so they're preserved.
        assert normalize_scopes({"*:*", "platform.tenants:create"}) == [
            "*:*",
            "platform.tenants:create",
        ]

    def test_no_redundancy_unchanged(self):
        assert normalize_scopes({"assets:read", "teams:list"}) == ["assets:read", "teams:list"]

    def test_dedup_exact(self):
        assert normalize_scopes(["assets:read", "assets:read"]) == ["assets:read"]
