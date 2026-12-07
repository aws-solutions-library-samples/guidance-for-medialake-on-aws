"""The Neptune cross-tenant gate enforces the carve-out.

``run_neptune_query`` gates cross-tenant queries on ``can_mutate(ctx)``, not
``ctx.is_admin``. ``can_mutate`` routes through ``permission_granted`` (via
``RequestContext.has_any_permission``), so a tenant ``*:*`` / ``is_admin``
principal can no longer reach cross-tenant Neptune data through a principal
attribute. The existing ``test_auth_gate.py`` proves ``can_mutate`` in
isolation; this suite proves the **route wiring** end-to-end — that the guard
actually gates the real handler — which no other test exercises.

These drive the REAL ``routes.neptune.run_neptune_query`` with a REAL
``RequestContext`` and the REAL ``require_platform_admin`` / ``can_mutate``
(only the request-context lookup, the parsed body, and the Neptune I/O are
patched), asserting the raise / execution outcome — not a re-implementation.
"""

from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

# ``neptune_client`` is provided by a Lambda layer at runtime and is not
# pip-installed for tests. ``routes.neptune`` → ``services.neptune_console``
# imports it at module load, so stub it (with the exception types the service
# catches) before importing the route. This mirrors the central layer-module
# stubbing in backend/conftest.py.
if "neptune_client" not in sys.modules:
    _nc = ModuleType("neptune_client")
    _nc.NeptuneClient = MagicMock()
    _nc.NeptuneClientError = type("NeptuneClientError", (Exception,), {})
    _nc.TenantIsolationError = type("TenantIsolationError", (Exception,), {})
    sys.modules["neptune_client"] = _nc

import routes.neptune as neptune_route  # noqa: E402

import auth as platform_auth  # noqa: E402
from models import NeptuneQueryRequest  # noqa: E402
from shared_utilities.exceptions import ForbiddenError  # noqa: E402
from shared_utilities.request_context import RequestContext  # noqa: E402

# A read-only openCypher query so the mutation guard is not what trips the test —
# we are isolating the cross-tenant authority check.
_READ_QUERY = "MATCH (n) RETURN n LIMIT 1"


def _invoke(ctx: RequestContext, *, cross_tenant: bool):
    """Drive the real ``run_neptune_query`` with ``ctx`` and a parsed request.

    Patches only the request-context lookup (so ``require_platform_admin`` sees
    ``ctx``), the request-body parse, and the Neptune I/O — the authority
    decision (``require_platform_admin`` + ``can_mutate``) runs for real.
    Returns the mock ``neptune_console`` so callers can assert execution.
    """
    req = NeptuneQueryRequest(query=_READ_QUERY, cross_tenant=cross_tenant)
    fake_console = MagicMock()
    fake_console.is_configured.return_value = True
    fake_console.execute_query.return_value = {"ok": True, "rows": []}

    with (
        patch.object(platform_auth, "get_current_context", return_value=ctx),
        patch.object(neptune_route, "parse_request_body", return_value=req),
        patch.object(neptune_route, "neptune_console", fake_console),
        patch.object(neptune_route, "audit", MagicMock()),
    ):
        neptune_route.run_neptune_query()
    return fake_console


class TestNeptuneCrossTenantCarveOut:
    def test_tenant_star_admin_denied_entering_console(self):
        """A tenant ``*:*`` (``is_admin=True``, no platform scope) is denied at
        ``require_platform_admin`` — it never reaches the cross-tenant data.

        Pre-2.6 this principal passed ``require_platform_admin`` via ``is_admin``
        AND the cross-tenant gate via ``is_admin``; now it is denied."""
        ctx = RequestContext(permissions=["*:*"], is_admin=True, tenant_id="t-1")
        with pytest.raises(ForbiddenError):
            _invoke(ctx, cross_tenant=True)

    def test_read_only_console_admin_denied_cross_tenant(self):
        """A read-only console principal enters the console but CANNOT run a
        cross-tenant query — the ``can_mutate`` gate (write scope) denies it."""
        ctx = RequestContext(permissions=["platform.console:read"], is_admin=False, tenant_id="t-1")
        with pytest.raises(ForbiddenError, match="[Cc]ross-tenant"):
            _invoke(ctx, cross_tenant=True)

    def test_read_only_console_admin_allowed_own_tenant(self):
        """The same read-only principal CAN run a tenant-scoped (non-cross-tenant)
        query — the gate only blocks the cross-tenant path (no over-deny)."""
        ctx = RequestContext(permissions=["platform.console:read"], is_admin=False, tenant_id="t-1")
        console = _invoke(ctx, cross_tenant=False)
        # Own-tenant query executes, scoped to the caller's tenant.
        console.execute_query.assert_called_once()
        assert console.execute_query.call_args.args[2] == "t-1"

    def test_platform_star_admin_allowed_cross_tenant(self):
        """A genuine platform admin (``platform.*:*`` — the seed combo) passes
        both gates and runs the cross-tenant query (tenant scope cleared)."""
        ctx = RequestContext(permissions=["*:*", "platform.*:*"], is_admin=True, tenant_id="t-1")
        console = _invoke(ctx, cross_tenant=True)
        console.execute_query.assert_called_once()
        # cross_tenant=True clears the tenant scope on the downstream call.
        assert console.execute_query.call_args.args[2] == ""

    def test_console_execute_scope_allowed_cross_tenant(self):
        """A ``platform.console:execute`` (write) scope also satisfies the
        cross-tenant gate via ``can_mutate``."""
        ctx = RequestContext(
            permissions=["platform.console:execute"], is_admin=False, tenant_id="t-1"
        )
        console = _invoke(ctx, cross_tenant=True)
        console.execute_query.assert_called_once()
        assert console.execute_query.call_args.args[2] == ""
