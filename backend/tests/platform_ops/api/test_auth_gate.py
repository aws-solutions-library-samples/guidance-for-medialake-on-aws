"""The Platform Console gate enforces the carve-out.

``require_platform_admin`` / ``can_mutate`` must admit ONLY an explicit
platform-console scope (routed through ``permission_granted`` via
``RequestContext.has_any_permission``). A tenant ``*:*`` / ``is_admin`` principal
— which used to pass via the dropped ``ctx.is_admin or`` disjunct — is now denied.
A genuine platform admin (who holds ``platform.*:*``) still passes.

These drive the REAL gate with a REAL ``RequestContext`` (patching only the
request-context lookup), asserting the boolean/raise outcome — not a
re-implementation.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

import auth as platform_auth
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext


def _run_gate(ctx: RequestContext) -> RequestContext:
    with patch.object(platform_auth, "get_current_context", return_value=ctx):
        return platform_auth.require_platform_admin()


class TestRequirePlatformAdmin:
    def test_tenant_star_admin_denied(self):
        """A tenant ``*:*`` (``is_admin=True``, no platform scope) is DENIED."""
        ctx = RequestContext(permissions=["*:*"], is_admin=True)
        with pytest.raises(ForbiddenError):
            _run_gate(ctx)

    def test_is_admin_flag_alone_denied(self):
        """The ``is_admin`` flag with no platform scope grants nothing (retired)."""
        ctx = RequestContext(permissions=[], is_admin=True)
        with pytest.raises(ForbiddenError):
            _run_gate(ctx)

    def test_explicit_platform_star_admin_passes(self):
        """A genuine platform admin (``platform.*:*``) passes — hierarchy match
        on ``platform.console:read``."""
        ctx = RequestContext(permissions=["platform.*:*"], is_admin=False)
        assert _run_gate(ctx) is ctx

    def test_platform_console_read_scope_passes(self):
        ctx = RequestContext(permissions=["platform.console:read"], is_admin=False)
        assert _run_gate(ctx) is ctx

    def test_platform_console_execute_scope_passes(self):
        ctx = RequestContext(permissions=["platform.console:execute"], is_admin=False)
        assert _run_gate(ctx) is ctx


class TestCanMutate:
    def test_tenant_star_admin_cannot_mutate(self):
        """A tenant ``*:*`` cannot mutate — the write gate requires an explicit
        platform write scope."""
        ctx = RequestContext(permissions=["*:*"], is_admin=True)
        assert platform_auth.can_mutate(ctx) is False

    def test_read_only_scope_cannot_mutate(self):
        """A read-only console scope is not sufficient to mutate."""
        ctx = RequestContext(permissions=["platform.console:read"], is_admin=False)
        assert platform_auth.can_mutate(ctx) is False

    def test_platform_star_admin_can_mutate(self):
        ctx = RequestContext(permissions=["platform.*:*"], is_admin=False)
        assert platform_auth.can_mutate(ctx) is True

    def test_console_execute_scope_can_mutate(self):
        ctx = RequestContext(permissions=["platform.console:execute"], is_admin=False)
        assert platform_auth.can_mutate(ctx) is True
