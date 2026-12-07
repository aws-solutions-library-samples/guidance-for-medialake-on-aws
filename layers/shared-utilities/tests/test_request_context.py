"""Tests for shared_utilities.request_context — P1 security-critical module.

Covers: store/retrieve fields, empty context, thread isolation, permission
helpers, team membership, and can_access_* methods.
"""

import threading

import pytest
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    get_request_context,
    set_request_context,
)


@pytest.fixture(autouse=True)
def _clean_context():
    """Reset context before and after each test."""
    clear_request_context()
    yield
    clear_request_context()


# ---------------------------------------------------------------------------
# Store / retrieve fields
# ---------------------------------------------------------------------------


class TestStoreRetrieve:
    def test_set_and_get(self):
        ctx = RequestContext(tenant_id="t-1", user_id="u-1", email="a@b.com")
        set_request_context(ctx)
        retrieved = get_request_context()
        assert retrieved.tenant_id == "t-1"
        assert retrieved.user_id == "u-1"
        assert retrieved.email == "a@b.com"

    def test_all_fields(self):
        ctx = RequestContext(
            tenant_id="t-1",
            user_id="u-1",
            email="a@b.com",
            correlation_id="corr-1",
            request_id="req-1",
            teams=["team-a"],
            permissions=["read", "write"],
            is_admin=True,
            source_ip="1.2.3.4",
            user_agent="test-agent",
            environment="dev",
            raw_claims={"sub": "u-1"},
        )
        set_request_context(ctx)
        r = get_request_context()
        assert r.teams == ["team-a"]
        assert r.is_admin is True
        assert r.raw_claims == {"sub": "u-1"}

    def test_clear_context(self):
        set_request_context(RequestContext(tenant_id="t-1"))
        clear_request_context()
        ctx = get_request_context()
        assert ctx.tenant_id == ""


# ---------------------------------------------------------------------------
# Empty / default context
# ---------------------------------------------------------------------------


class TestEmptyContext:
    def test_default_context_when_not_set(self):
        ctx = get_request_context()
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""
        assert ctx.teams == []
        assert ctx.permissions == []
        assert ctx.is_admin is False

    def test_default_constructor(self):
        ctx = RequestContext()
        assert ctx.tenant_id == ""
        assert ctx.correlation_id == ""


# ---------------------------------------------------------------------------
# Thread isolation (contextvars are per-thread by default in threads)
# ---------------------------------------------------------------------------


class TestThreadIsolation:
    def test_context_not_shared_across_threads(self):
        """Each thread gets its own context (contextvars default)."""
        set_request_context(RequestContext(tenant_id="main-thread"))
        results = {}

        def worker():
            # New thread should NOT see the main thread's context
            ctx = get_request_context()
            results["worker_tenant"] = ctx.tenant_id

        t = threading.Thread(target=worker)
        t.start()
        t.join()

        # Worker should get empty default context
        assert results["worker_tenant"] == ""
        # Main thread context is unaffected
        assert get_request_context().tenant_id == "main-thread"


# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------


class TestPermissionHelpers:
    """Permission helpers delegate to the ``permission_granted`` matcher, so
    they honor the ``resource:action`` grammar, wildcards, and the platform
    carve-out. ``is_admin`` is NOT an authority source here."""

    def test_has_permission_present(self):
        ctx = RequestContext(permissions=["assets:read", "assets:write"])
        assert ctx.has_permission("assets:read") is True

    def test_has_permission_absent(self):
        ctx = RequestContext(permissions=["assets:read"])
        assert ctx.has_permission("assets:delete") is False

    def test_is_admin_does_not_grant_permission(self):
        """``is_admin`` no longer participates: only the matcher decides.

        A principal with the ``is_admin`` flag but no matching scope is denied
        (the flag is retired as an authority source). Grants must come
        from the ``permissions`` scope set via ``permission_granted``.
        """
        ctx = RequestContext(is_admin=True, permissions=[])
        assert ctx.has_permission("assets:read") is False

    def test_tenant_wildcard_grants_tenant_but_not_platform(self):
        """A tenant ``*:*`` grants any tenant scope but never a ``platform.*``
        capability (the carve-out), even when ``is_admin`` is set."""
        ctx = RequestContext(is_admin=True, permissions=["*:*"])
        assert ctx.has_permission("assets:read") is True
        assert ctx.has_permission("users:create") is True
        assert ctx.has_permission("platform.tenants:create") is False
        assert ctx.has_any_permission("platform.members:write") is False

    def test_explicit_platform_grant_permits_platform(self):
        """An explicit ``platform.*:*`` grant permits platform scopes."""
        ctx = RequestContext(permissions=["*:*", "platform.*:*"])
        assert ctx.has_permission("platform.tenants:create") is True
        assert ctx.has_all_permissions("platform.members:write", "assets:read") is True

    def test_has_any_permission(self):
        ctx = RequestContext(permissions=["assets:read"])
        assert ctx.has_any_permission("assets:read", "assets:write") is True
        assert ctx.has_any_permission("assets:delete", "users:create") is False

    def test_has_all_permissions(self):
        ctx = RequestContext(permissions=["assets:read", "assets:write", "assets:delete"])
        assert ctx.has_all_permissions("assets:read", "assets:write") is True
        assert ctx.has_all_permissions("assets:read", "users:create") is False


# ---------------------------------------------------------------------------
# Team membership and access checks
# ---------------------------------------------------------------------------


class TestTeamAndAccess:
    def test_is_in_team(self):
        ctx = RequestContext(teams=["alpha", "beta"])
        assert ctx.is_in_team("alpha") is True
        assert ctx.is_in_team("gamma") is False

    def test_can_access_user_self(self):
        ctx = RequestContext(user_id="u-1")
        assert ctx.can_access_user("u-1") is True

    def test_can_access_user_other_denied(self):
        ctx = RequestContext(user_id="u-1")
        assert ctx.can_access_user("u-2") is False

    def test_can_access_user_admin(self):
        ctx = RequestContext(user_id="u-1", is_admin=True)
        assert ctx.can_access_user("u-2") is True

    def test_can_access_tenant(self):
        ctx = RequestContext(tenant_id="t-1")
        assert ctx.can_access_tenant("t-1") is True
        assert ctx.can_access_tenant("t-2") is False


# ---------------------------------------------------------------------------
# metadata_grants (Schema Service) — lazy parse of the
# ``metadataGrants`` authorizer-context field into list[MetadataGrant].
# ---------------------------------------------------------------------------


class TestMetadataGrants:
    def test_absent_field_yields_empty_list(self):
        ctx = RequestContext(tenant_id="t-1")
        assert ctx.metadata_grants_json == ""
        assert ctx.metadata_grants == []

    def test_empty_array_string_yields_empty_list(self):
        ctx = RequestContext(metadata_grants_json="[]")
        assert ctx.metadata_grants == []

    def test_parses_grants_into_models(self):
        from shared_utilities.metadata_grants import MetadataGrant

        ctx = RequestContext(
            metadata_grants_json=(
                '[{"actions":["write"],"namespaces":["*"]},'
                '{"actions":["promote"],"namespaces":["ns-a"],"scopes":["asset"]}]'
            )
        )
        grants = ctx.metadata_grants
        assert len(grants) == 2
        assert all(isinstance(g, MetadataGrant) for g in grants)
        assert grants[0].actions == ["write"]
        assert grants[0].namespaces == ["*"]
        assert grants[0].scopes is None
        assert grants[1].scopes == ["asset"]

    def test_malformed_json_yields_empty_list(self):
        ctx = RequestContext(metadata_grants_json="not-json{")
        assert ctx.metadata_grants == []

    def test_non_list_json_yields_empty_list(self):
        ctx = RequestContext(metadata_grants_json='{"actions":["write"]}')
        assert ctx.metadata_grants == []

    def test_malformed_entry_is_dropped_others_kept(self):
        # First entry has no actions (invalid MetadataGrant author-shape is
        # tolerated at parse — but a totally wrong type is dropped); the valid
        # one survives.
        ctx = RequestContext(
            metadata_grants_json='["not-a-dict",{"actions":["write"],"namespaces":["*"]}]'
        )
        grants = ctx.metadata_grants
        assert len(grants) == 1
        assert grants[0].actions == ["write"]

    def test_parse_is_cached_until_string_changes(self):
        ctx = RequestContext(metadata_grants_json='[{"actions":["write"],"namespaces":["*"]}]')
        first = ctx.metadata_grants
        second = ctx.metadata_grants
        assert first is second  # cached — same object on repeat read
        ctx.metadata_grants_json = "[]"
        assert ctx.metadata_grants == []  # cache invalidated by the new string
