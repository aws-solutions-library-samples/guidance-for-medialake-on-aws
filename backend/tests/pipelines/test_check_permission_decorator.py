"""Regression tests for the pipelines ``check_permission`` decorator.

WHY THIS FILE EXISTS
--------------------
The decorator used to read the caller's role from ``get_current_context().role``
and fall back to the least-privileged role when absent::

    role = getattr(ctx, "role", None) or "viewer"
    if not has_permission(role, permission): deny

``RequestContext`` has **no** ``role`` field. The middleware populates
``permissions`` from the ``custom:permissions`` JWT claim and never sets a role.
So in every deployed environment *every* caller — including a platform
administrator holding ``*:*`` — resolved to the fallback role, and any capability
that role happens to lack was denied outright. That made
``pipelines:read_logs`` and ``pipelines.costs:read`` unreachable for everyone:
the logs, log-search and cost endpoints returned 401 to all callers.

The unit suite was green throughout, because its helpers set an ad-hoc
``ctx.role`` attribute — feeding the decorator an input production never
provides. These tests pin the **production shape** (scopes, no role) so the same
class of defect cannot pass again.
"""

from __future__ import annotations

import pytest
from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError


@pytest.fixture(autouse=True)
def _clean_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()
    yield
    clear_request_context()


def _guarded(permission: str):
    """Return a no-arg callable guarded by ``check_permission``."""
    from pipelines.api.auth import check_permission

    @check_permission(permission)
    def _fn():
        return "allowed"

    return _fn


def _set_scopes(*scopes: str, role: str | None = None):
    from shared_utilities.request_context import RequestContext, set_request_context

    ctx = RequestContext(tenant_id="t-1", user_id="u-1", permissions=list(scopes))
    if role is not None:
        ctx.role = role
    set_request_context(ctx)
    return ctx


# ---------------------------------------------------------------------------
# The exact shapes that were broken
# ---------------------------------------------------------------------------


class TestProductionShapeScopesOnly:
    """A real caller carries scopes and no role. That must be sufficient."""

    @pytest.mark.parametrize(
        "permission",
        ["pipelines:read_logs", "pipelines.costs:read", "pipelines:read"],
    )
    def test_platform_admin_wildcard_is_allowed(self, permission: str) -> None:
        """`*:*` is what a PlatformAdministrator actually carries.

        This is the case that returned 401 in the deployed environment.
        """
        _set_scopes("*:*", "platform.*:*")
        assert _guarded(permission)() == "allowed"

    def test_editor_scope_list_grants_read_logs(self) -> None:
        _set_scopes("pipelines:read", "pipelines:read_logs", "pipelines.costs:read")
        assert _guarded("pipelines:read_logs")() == "allowed"

    def test_viewer_scope_list_is_denied_read_logs(self) -> None:
        """The capability separation must still hold — this is the point of it."""
        _set_scopes("pipelines:read", "pipelines:list")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()

    def test_viewer_scope_list_is_denied_costs(self) -> None:
        _set_scopes("pipelines:read", "pipelines:list")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines.costs:read")()

    def test_viewer_scope_list_still_allows_documents(self) -> None:
        """Documents are not log content, so viewer keeps artifact access."""
        _set_scopes("pipelines:read", "pipelines:list")
        assert _guarded("pipelines:read")() == "allowed"

    def test_exact_action_match_is_required(self) -> None:
        """`pipelines:read` must NOT satisfy `pipelines:read_logs`.

        Action matching is exact (or the `*` wildcard); a prefix relationship
        between the action names is not a grant.
        """
        _set_scopes("pipelines:read")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()


class TestFailClosed:
    """No context, no scopes, and no role must all deny."""

    def test_no_context_denies(self) -> None:
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()

    def test_empty_scopes_deny(self) -> None:
        _set_scopes()
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()

    def test_absent_role_does_not_grant_a_default_roles_permissions(self) -> None:
        """The regression in one line.

        With no scopes and no role the decorator must deny even
        ``pipelines:read`` — previously the absent role silently became the
        least-privileged role, which *does* hold ``pipelines:read``, so a
        contextless call was quietly allowed onto read routes.
        """
        _set_scopes()
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read")()

    def test_unrelated_scope_denies(self) -> None:
        _set_scopes("assets:read", "collections:list")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()

    def test_a_faulting_matcher_denies_rather_than_500s(self) -> None:
        from shared_utilities.request_context import RequestContext, set_request_context

        class _Exploding(RequestContext):
            def has_permission(self, permission: str) -> bool:  # noqa: ARG002
                raise RuntimeError("matcher blew up")

        set_request_context(_Exploding(tenant_id="t-1", user_id="u-1"))
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()


class TestRolePathRetained:
    """The static role table stays usable as an independent second source."""

    def test_role_alone_grants(self) -> None:
        _set_scopes(role="admin")
        assert _guarded("pipelines:read_logs")() == "allowed"

    def test_role_alone_still_respects_the_table(self) -> None:
        _set_scopes(role="viewer")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read_logs")()

    def test_scope_grants_even_when_role_would_deny(self) -> None:
        """Either source may grant; they are ORed, not ANDed.

        A caller whose scopes say yes is allowed regardless of a stale or
        conflicting role, so the role table can never become a second veto.
        """
        _set_scopes("pipelines:read_logs", role="viewer")
        assert _guarded("pipelines:read_logs")() == "allowed"

    def test_unknown_role_is_not_a_grant(self) -> None:
        _set_scopes(role="wizard")
        with pytest.raises(UnauthorizedError):
            _guarded("pipelines:read")()


class TestPlatformCarveOut:
    """A tenant wildcard must not reach platform-namespaced capabilities."""

    def test_tenant_wildcard_does_not_grant_platform_scope(self) -> None:
        _set_scopes("*:*")
        with pytest.raises(UnauthorizedError):
            _guarded("platform.pipelines:manage")()

    def test_explicit_platform_grant_works(self) -> None:
        _set_scopes("*:*", "platform.*:*")
        assert _guarded("platform.pipelines:manage")() == "allowed"
