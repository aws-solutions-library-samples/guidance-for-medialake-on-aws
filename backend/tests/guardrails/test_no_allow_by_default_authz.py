"""Guardrail: no authorization path returns allow-by-default.

AVP (via the edge authorizer) is the single, fail-closed decision
point and removes the competing/fail-open paths. This guardrail locks the
fail-closed invariant on the pipeline paths that were fixed, so a regression to
``return True``-by-default is impossible:

- ``pipelines/infra/avp_gateway.py`` — the in-handler AVP gateway is
  non-authoritative and MUST never grant an allow-by-default (previously it
  ``return True``-d when "enabled but not implemented" — a fail-open
  violation). It must return ``False`` in every mode.
- ``pipelines/api/auth.py`` — the ``check_permission`` decorator is fail-closed
  defence-in-depth: a missing/empty role and an unmatched permission both DENY
  (HTTP 403), never allow-by-default.

Behavioral guardrail (mirrors the intent of the AST-scan guardrails in this
directory, but asserts the runtime contract directly).
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# The pipelines bundle uses bare imports (infra.*, domain.*, api.*).
_PIPELINES_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _PIPELINES_ROOT not in sys.path:
    sys.path.insert(0, _PIPELINES_ROOT)


class TestAvpGatewayNeverAllowsByDefault:
    """The in-handler AVP gateway must never grant an allow-by-default."""

    @pytest.mark.parametrize("enabled", ["false", "true"])
    def test_gateway_denies_in_every_mode(self, monkeypatch, enabled):
        monkeypatch.setenv("ENABLE_AVP_AUTHORIZATION", enabled)
        from infra.avp_gateway import AVPAuthorizationGateway

        gw = AVPAuthorizationGateway()
        # Whether AVP is "disabled" or "enabled but redundant", the gateway is
        # non-authoritative and fail-closed — it never returns True.
        assert gw.is_authorized("User", "u1", "pipelines:read") is False
        assert gw.is_authorized("User", "u1", "pipelines:delete", "Pipeline", "p1") is False


class TestCheckPermissionFailClosed:
    """The check_permission decorator denies on missing context / unmatched perm."""

    def _decorated(self, permission: str):
        from api.auth import check_permission

        @check_permission(permission)
        def _handler():
            return {"ok": True}

        return _handler

    def test_missing_role_denies(self):
        """No role on the context → least-privileged viewer → create is denied."""
        from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError

        ctx = MagicMock(spec=[])  # no ``role`` attribute
        ctx.user_id = "u1"
        handler = self._decorated("pipelines:create")
        with patch("shared_utilities.get_current_context", return_value=ctx):
            with pytest.raises(UnauthorizedError):
                handler()

    def test_viewer_denied_for_write(self):
        from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError

        ctx = MagicMock()
        ctx.role = "viewer"
        ctx.user_id = "u1"
        # A caller with NO granted scopes: has_permission must REPORT that,
        # not auto-mock to a truthy value. A bare MagicMock's auto-attribute
        # returns a Mock (truthy), which models a caller whose scope check
        # GRANTS everything — the opposite of the scenario under test.
        ctx.has_permission = MagicMock(return_value=False)
        handler = self._decorated("pipelines:delete")
        with patch("shared_utilities.get_current_context", return_value=ctx):
            with pytest.raises(UnauthorizedError):
                handler()

    def test_editor_allowed_for_granted_but_denied_for_ungranted(self):
        """Sanity: static RBAC still grants legitimately — it is not deny-all.

        Editor has pipelines:read but not pipelines.circuits:manage (admin-only)."""
        from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError

        ctx = MagicMock()
        ctx.role = "editor"
        ctx.user_id = "u1"
        ctx.has_permission = MagicMock(return_value=False)  # role path only
        with patch("shared_utilities.get_current_context", return_value=ctx):
            assert self._decorated("pipelines:read")() == {"ok": True}
            with pytest.raises(UnauthorizedError):
                self._decorated("pipelines.circuits:manage")()

    def test_scope_grant_alone_allows(self):
        """The scope path (custom:permissions) grants without a role — this is
        how every real caller is authorized (RequestContext has no role)."""
        ctx = MagicMock()
        ctx.role = None
        ctx.user_id = "u1"
        ctx.has_permission = MagicMock(return_value=True)
        with patch("shared_utilities.get_current_context", return_value=ctx):
            assert self._decorated("pipelines:read")() == {"ok": True}
        ctx.has_permission.assert_called_with("pipelines:read")
