"""The in-code plane gate for the failed-message inbox.

This file exists because the obvious implementation was wrong. The inbox routes
first reused ``require_platform_admin``, the gate every other route in this API
uses — and that gate demands a ``platform.console`` scope. The result would have
been that nobody could be given a DLQ inbox without also being given a shell for
running arbitrary OpenSearch and Neptune commands, which is the exact coupling the
separate ``platform.observability`` resource was introduced to break. The route
table said one thing and the code said another, and the code wins.

So the property under test is not "the gate admits admins". It is that the two
gates are genuinely independent in both directions.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

import auth as platform_auth
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext


def _run(ctx: RequestContext) -> RequestContext:
    with patch.object(platform_auth, "get_current_context", return_value=ctx):
        return platform_auth.require_observability_access()


def _denied(ctx: RequestContext) -> bool:
    try:
        _run(ctx)
    except ForbiddenError:
        return True
    return False


class TestTheTwoGatesAreIndependent:
    def test_an_observability_only_holder_is_admitted(self):
        """The bug this file was written for. Before the dedicated gate this caller
        passed the edge check and was then refused by the code."""
        ctx = RequestContext(permissions=["platform.observability:read"], is_admin=False)
        assert _run(ctx) is ctx

    def test_an_observability_only_holder_is_still_refused_the_console(self):
        """The other direction: an inbox grant must not become a shell grant."""
        ctx = RequestContext(permissions=["platform.observability:read"], is_admin=False)
        with patch.object(platform_auth, "get_current_context", return_value=ctx):
            with pytest.raises(ForbiddenError):
                platform_auth.require_platform_admin()

    def test_a_console_only_holder_is_refused_the_inbox(self):
        """Shell access does not confer access to stored customer payloads."""
        ctx = RequestContext(permissions=["platform.console:execute"], is_admin=False)
        assert _denied(ctx) is True


class TestAdmittedScopes:
    @pytest.mark.parametrize(
        "granted",
        [
            "platform.observability:read",
            "platform.observability:replay",
            "platform.observability:discard",
            "platform.observability:*",
            "platform.*:*",
        ],
    )
    def test_any_observability_scope_admits_the_caller(self, granted):
        """The gate answers "are you on this plane", not "may you do this thing".
        The per-action check happens at the edge from the route table; re-deriving it
        here would duplicate the table in code and drift from it."""
        ctx = RequestContext(permissions=[granted], is_admin=False)
        assert _run(ctx) is ctx

    def test_the_seeded_platform_admin_is_admitted(self):
        """Via ``platform.*:*``, which is why the deploy-time seed needed no change."""
        assert _run(RequestContext(permissions=["platform.*:*"], is_admin=False)) is not None


class TestRefusedScopes:
    def test_a_tenant_wildcard_is_refused(self):
        """Platform carve-out. A tenant super-admin must not reach another tenant's failed
        payloads, and the inbox is cross-tenant by design."""
        assert _denied(RequestContext(permissions=["*:*"], is_admin=True)) is True

    def test_the_bare_resource_wildcard_is_refused(self):
        assert _denied(RequestContext(permissions=["*"], is_admin=True)) is True

    def test_the_is_admin_flag_alone_grants_nothing(self):
        """The flag is retired as an authority source; only explicit scopes count."""
        assert _denied(RequestContext(permissions=[], is_admin=True)) is True

    def test_no_permissions_is_refused(self):
        assert _denied(RequestContext(permissions=[], is_admin=False)) is True

    def test_an_unrelated_platform_scope_is_refused(self):
        """Holding one platform capability does not imply the others — each
        ``platform.*`` resource is granted on its own."""
        assert _denied(RequestContext(permissions=["platform.tenants:read"])) is True

    def test_a_similarly_named_tenant_scope_is_refused(self):
        """A tenant-plane resource that merely looks like the platform one must not
        match; the prefix carve-out is on ``platform.``, not on the word."""
        assert _denied(RequestContext(permissions=["observability:read"])) is True


class TestRefusalMessage:
    def test_the_refusal_names_the_capability_needed(self):
        """So an operator can ask for the right thing rather than asking for admin."""
        ctx = RequestContext(permissions=[], is_admin=False)
        with patch.object(platform_auth, "get_current_context", return_value=ctx):
            with pytest.raises(ForbiddenError) as raised:
                platform_auth.require_observability_access()
        assert "observability" in str(raised.value).lower()
