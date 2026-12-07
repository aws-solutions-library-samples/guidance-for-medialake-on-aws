"""Tests for shared_utilities.permissions — P1 security-critical module.

Covers: parse_permission valid/invalid, matches_resource exact/wildcard/no-match,
ACTIONS/RESOURCES registries, and hypothesis property-based strategies.
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.permissions import (
    ACTIONS,
    RESOURCES,
    SCHEMA_VERSION,
    matches_resource,
    normalize_scopes,
    parse_permission,
    permission_granted,
)

# ---------------------------------------------------------------------------
# parse_permission — unit tests
# ---------------------------------------------------------------------------


class TestParsePermission:
    def test_simple_permission(self):
        resource, action = parse_permission("teams:read")
        assert resource == "teams"
        assert action == "read"

    def test_dotted_resource(self):
        resource, action = parse_permission("teams.members:add")
        assert resource == "teams.members"
        assert action == "add"

    def test_wildcard_action(self):
        resource, action = parse_permission("assets:*")
        assert resource == "assets"
        assert action == "*"

    def test_multiple_colons(self):
        """Only the first colon is used as separator."""
        resource, action = parse_permission("teams:read:extra")
        assert resource == "teams"
        assert action == "read:extra"

    def test_missing_colon_raises(self):
        with pytest.raises(ValueError, match="missing ':'"):
            parse_permission("invalid")

    def test_empty_string_raises(self):
        with pytest.raises(ValueError):
            parse_permission("")


# ---------------------------------------------------------------------------
# matches_resource — unit tests
# ---------------------------------------------------------------------------


class TestMatchesResource:
    def test_exact_match(self):
        assert matches_resource("teams", "teams") is True

    def test_exact_no_match(self):
        assert matches_resource("teams", "assets") is False

    def test_global_wildcard(self):
        assert matches_resource("*", "anything.here") is True

    def test_hierarchy_wildcard_matches_child(self):
        assert matches_resource("teams.*", "teams.members") is True

    def test_hierarchy_wildcard_matches_parent(self):
        assert matches_resource("teams.*", "teams") is True

    def test_hierarchy_wildcard_no_match(self):
        assert matches_resource("teams.*", "assets") is False

    def test_hierarchy_wildcard_deep_child(self):
        assert matches_resource("teams.*", "teams.members.roles") is True

    def test_partial_prefix_no_match(self):
        """'teams.*' should NOT match 'teamsters'."""
        assert matches_resource("teams.*", "teamsters") is False

    def test_non_wildcard_suffix(self):
        """A pattern like 'teams.members' is exact, not a wildcard."""
        assert matches_resource("teams.members", "teams.members") is True
        assert matches_resource("teams.members", "teams") is False


# ---------------------------------------------------------------------------
# ACTIONS / RESOURCES registries
# ---------------------------------------------------------------------------


class TestRegistries:
    def test_actions_contains_crud(self):
        for action in ("create", "read", "update", "delete", "list"):
            assert action in ACTIONS

    def test_actions_contains_wildcard(self):
        assert "*" in ACTIONS

    def test_resources_contains_core(self):
        for resource in ("assets", "collections", "teams", "users", "pipelines"):
            assert resource in RESOURCES

    def test_resources_contains_sub_resources(self):
        assert "teams.members" in RESOURCES
        assert "assets.versions" in RESOURCES

    def test_no_empty_strings(self):
        assert "" not in ACTIONS
        assert "" not in RESOURCES


# ---------------------------------------------------------------------------
# Schema version
# ---------------------------------------------------------------------------


class TestSchemaVersion:
    def test_schema_version_is_positive_int(self):
        """The registry exposes an explicit, positive integer schema version."""
        assert isinstance(SCHEMA_VERSION, int)
        assert not isinstance(SCHEMA_VERSION, bool)
        assert SCHEMA_VERSION >= 1

    def test_current_schema_version_is_1(self):
        """v2 ships schema version 1 (bumped only on a stable-contract change)."""
        assert SCHEMA_VERSION == 1

    def test_reconciled_capabilities_registered(self):
        """Reconciliation: seed/route capabilities are catalogued.

        The resources/actions that were enforced-but-unregistered before this
        story (the AC #6 drift) must now be present in the registry.
        """
        for resource in ("integrations", "integrations.audit", "platform.tenants"):
            assert resource in RESOURCES
        for action in ("link", "test", "rotate", "write"):
            assert action in ACTIONS


# ---------------------------------------------------------------------------
# Hypothesis property-based tests
# ---------------------------------------------------------------------------


# Strategy: valid resource from the known set
resource_st = st.sampled_from(sorted(RESOURCES))
action_st = st.sampled_from(sorted(ACTIONS))


class TestParsePermissionProperties:
    @settings(max_examples=100)
    @given(resource=resource_st, action=action_st)
    def test_roundtrip(self, resource: str, action: str):
        """parse_permission(f"{resource}:{action}") always returns (resource, action)."""
        perm = f"{resource}:{action}"
        r, a = parse_permission(perm)
        assert r == resource
        assert a == action


class TestMatchesResourceProperties:
    @settings(max_examples=100)
    @given(resource=resource_st)
    def test_global_wildcard_matches_all(self, resource: str):
        """Global wildcard '*' matches every known resource."""
        assert matches_resource("*", resource) is True

    @settings(max_examples=100)
    @given(resource=resource_st)
    def test_exact_self_match(self, resource: str):
        """Every resource matches itself exactly."""
        assert matches_resource(resource, resource) is True

    @settings(max_examples=100)
    @given(
        parent=st.sampled_from(
            sorted(
                r
                for r in RESOURCES
                if "." not in r and any(s.startswith(r + ".") for s in RESOURCES)
            )
        ),
    )
    def test_hierarchy_wildcard_matches_children(self, parent: str):
        """A parent.* pattern matches all children of that parent."""
        pattern = f"{parent}.*"
        children = [r for r in RESOURCES if r.startswith(f"{parent}.")]
        for child in children:
            assert matches_resource(pattern, child) is True

    @settings(max_examples=50)
    @given(
        resource=resource_st,
        unrelated=st.text(
            alphabet=st.characters(whitelist_categories=("Ll",), whitelist_characters="."),
            min_size=1,
            max_size=20,
        ).filter(lambda s: s not in RESOURCES and not s.startswith("*")),
    )
    def test_exact_no_false_positive(self, resource: str, unrelated: str):
        """An exact resource pattern does not match an unrelated string."""
        if resource != unrelated:
            assert matches_resource(resource, unrelated) is False


# ---------------------------------------------------------------------------
# permission_granted — platform carve-out & matching
#
# ``permission_granted`` is the engine hot path (pre-token mints
# ``custom:permissions``; the authorizer enforces every route with it). Its
# behaviour — especially the platform carve-out — is the *stable contract* the
# registry is versioned against, so it must be locked against silent drift.
# ---------------------------------------------------------------------------


class TestPermissionGrantedCarveOut:
    """The platform carve-out: a global tenant wildcard never grants a
    ``platform``-namespaced permission; only an explicit ``platform.``-prefixed
    grant does. There is intentionally NO ``if "*:*": return True`` shortcut."""

    def test_full_tenant_wildcard_does_not_grant_platform(self):
        """``*:*`` must NOT satisfy a platform-namespaced requirement."""
        assert permission_granted(["*:*"], "platform.tenants:read") is False

    def test_resource_wildcard_does_not_grant_platform(self):
        """A global ``*`` resource must NOT satisfy a platform requirement."""
        assert permission_granted(["*:read"], "platform.tenants:read") is False

    def test_platform_hierarchy_grant_satisfies_platform(self):
        """An explicit ``platform.*`` grant DOES satisfy a platform requirement."""
        assert permission_granted(["platform.*:*"], "platform.tenants:read") is True

    def test_explicit_platform_resource_grant(self):
        """An exact platform-resource grant satisfies its requirement."""
        assert permission_granted(["platform.tenants:read"], "platform.tenants:read") is True

    def test_full_tenant_wildcard_grants_non_platform(self):
        """``*:*`` still grants ordinary tenant-scoped resources."""
        assert permission_granted(["*:*"], "assets:read") is True


class TestPermissionGrantedMatching:
    """General grant/deny matching semantics (the stable contract)."""

    def test_hierarchy_scope_grants_child(self):
        assert permission_granted(["teams.*:add"], "teams.members:add") is True

    def test_action_mismatch_denied(self):
        assert permission_granted(["assets:read"], "assets:delete") is False

    def test_action_wildcard_grants_any_action(self):
        assert permission_granted(["assets:*"], "assets:delete") is True

    def test_empty_required_denied(self):
        """A required permission with no colon is denied (fail-closed)."""
        assert permission_granted(["*:*"], "") is False

    def test_malformed_scope_is_skipped(self):
        """A scope with no colon is ignored, not matched."""
        assert permission_granted(["garbage"], "assets:read") is False

    def test_empty_scope_set_denied(self):
        assert permission_granted([], "assets:read") is False


# ---------------------------------------------------------------------------
# normalize_scopes — lossless minimisation
# ---------------------------------------------------------------------------


class TestNormalizeScopes:
    """``normalize_scopes`` drops scopes already implied by a broader scope,
    collapses a full tenant grant to ``*:*``, and — because the carve-out lives
    in ``permission_granted`` — PRESERVES ``platform.*`` scopes under ``*:*``."""

    def test_collapse_under_resource_wildcard(self):
        assert normalize_scopes(["assets:read", "assets:*"]) == ["assets:*"]

    def test_collapse_under_action_wildcard(self):
        assert normalize_scopes(["assets:read", "*:read"]) == ["*:read"]

    def test_full_tenant_collapses_to_star_star(self):
        assert normalize_scopes(["assets:read", "*:*", "teams:add"]) == ["*:*"]

    def test_platform_scope_preserved_under_full_tenant(self):
        """The carve-out means ``*:*`` does not absorb ``platform.*`` scopes."""
        assert normalize_scopes(["*:*", "platform.tenants:read"]) == [
            "*:*",
            "platform.tenants:read",
        ]

    def test_dedupes_identical_scopes(self):
        assert normalize_scopes(["assets:read", "assets:read"]) == ["assets:read"]

    def test_drops_malformed_scopes(self):
        assert normalize_scopes(["assets:read", "garbage", ""]) == ["assets:read"]

    def test_empty_input_returns_empty(self):
        assert normalize_scopes([]) == []


# ===========================================================================
# Agent Fabric route permission names and the
# run-content permission. The catalogue registers resources and actions;
# a full permission string is resource:action. A dotted sub-capability is not
# implied by its parent.
# ===========================================================================

from shared_utilities.permissions import permission_granted as _permission_granted  # noqa: E402


class TestAgentFabricRoutePermissionNames:
    """The resources and actions behind every /agents route
    permission are registered so the names can be granted to a role.
    """

    def test_br21_route_permission_names(self):
        # Resources required to be registered in the catalogue.
        for resource in ("agents", "skills", "agents.servers", "agents.actions", "platform.agents"):
            assert resource in RESOURCES, f"{resource} must be registered"
        # Actions required.
        for action in (
            "read",
            "invoke",
            "create",
            "edit",
            "delete",
            "deploy",
            "manage",
            "approve",
        ):
            assert action in ACTIONS, f"{action} must be registered"

    def test_dotted_sub_capability_not_implied_by_parent(self):
        """Agents:* does not grant agents.actions:approve or
        agents.servers:create — each dotted sub-capability is distinct.
        """
        assert _permission_granted(["agents:*"], "agents.actions:approve") is False
        assert _permission_granted(["agents:*"], "agents.servers:create") is False
        # But an explicit hierarchy grant does satisfy it.
        assert _permission_granted(["agents.actions:*"], "agents.actions:approve") is True


class TestReadRunContentPermission:
    """The new action read_run_content is registered so
    agents:read_run_content can be granted. Action matching is exact, so
    agents:read does not satisfy it and agents:* grants it only by wildcard.
    """

    def test_read_run_content_permission_T15(self):  # noqa: N802 - name fixed by plan
        assert "read_run_content" in ACTIONS
        # Exact matching: agents:read does NOT imply agents:read_run_content.
        assert _permission_granted(["agents:read"], "agents:read_run_content") is False
        assert _permission_granted(["agents:invoke"], "agents:read_run_content") is False
        # The explicit grant and the wildcard do.
        assert _permission_granted(["agents:read_run_content"], "agents:read_run_content") is True
        assert _permission_granted(["agents:*"], "agents:read_run_content") is True


class TestSystemPermissionSetsForAgents:
    """Viewer chats (agents:read + agents:invoke); Editor
    additionally gets skills writes, server writes, approve and
    agents:read_run_content; Admin via *:*; read_run_content is NOT in Viewer.
    """

    def test_editor_and_admin_not_viewer(self):
        from shared_utilities.system_permission_sets import build_system_permission_sets

        sets = build_system_permission_sets(is_default=True)
        viewer = sets["system-viewer"]["permissions"]
        editor = sets["system-editor"]["permissions"]
        admin = sets["tenant-administrators"]["permissions"]

        # Viewer: can chat, cannot read other users' run content.
        assert viewer.get("agents:read") is True
        assert viewer.get("agents:invoke") is True
        assert "agents:read_run_content" not in viewer

        # Editor: chat + the writes + read_run_content.
        assert editor.get("agents:read") is True
        assert editor.get("agents:invoke") is True
        assert editor.get("agents:read_run_content") is True
        for perm in (
            "skills:create",
            "skills:edit",
            "skills:delete",
            "agents.servers:create",
            "agents.servers:edit",
            "agents.servers:delete",
            "agents.actions:approve",
        ):
            assert editor.get(perm) is True, f"Editor must hold {perm}"

        # Admin is the tenant wildcard, which grants read_run_content by wildcard.
        assert admin.get("*:*") is True
        assert _permission_granted(list(admin), "agents:read_run_content") is True


class TestDualCopyInSync:
    """The authorizer carries a byte-identical catalogue copy."""

    def test_dual_copy_in_sync(self):
        import importlib.util
        import pathlib

        here = pathlib.Path(__file__).resolve()
        # tests/ -> shared-utilities/ -> layers/ -> repo root
        repo_root = here.parents[3]
        authorizer_copy = repo_root / "backend/src/auth/custom_authorizer/permissions.py"
        spec = importlib.util.spec_from_file_location("authorizer_permissions", authorizer_copy)
        assert spec is not None and spec.loader is not None
        auth_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(auth_mod)

        assert auth_mod.ACTIONS == ACTIONS
        assert auth_mod.RESOURCES == RESOURCES
