"""End-to-end handler tests for SERVICE-principal capability enforcement.

The security crux. Before this change the handler **skipped**
the route-permission check for ``SERVICE`` principals, so any SigV4-signed caller
with ``execute-api:Invoke`` was effectively unrestricted. The story removed that
skip: a service now flows through the SAME ``_evaluate_permission`` /
``permission_granted`` check as a human, so a service whose configured
``allowed_actions`` do not cover the route's required capability is **denied**.

The unit suites cover the pieces (``_evaluate_permission`` matching,
``_get_service_identity`` fail-closed, the IAM strategy, the policy-generator
passthrough), but nothing drove the **full authorizer handler** for a service
principal. Without this test, re-introducing the ``SERVICE`` route-permission
skip would not fail any test. This locks the wired-together behaviour:

- A service **with** the required capability on a permission-mapped route → Allow.
- A service **without** it (e.g. an unknown service resolving to ``[]``) → Deny.
- The downstream context still carries ``principalType=service`` / ``authStrategy=iam``.

Follows the stub-then-fresh-import convention of
``test_authorizer_permission_properties.py``: only the two Lambda-layer leaf deps
absent from the local venv (``jwt``, ``cachetools``) are stubbed, so every real
strategy, ``route_permissions``, ``policy_generator`` and ``permissions`` module
is genuinely exercised. Original ``sys.modules`` state is restored after the
handler module is captured, so later tests in the session are unaffected.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure the custom_authorizer source is importable (bare imports).
_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

# ---------------------------------------------------------------------------
# Import the REAL authorizer handler with only the two missing leaf deps stubbed.
# jwt (strategies.jwt_strategy) and cachetools (avp_client) ship via the
# authorizer Lambda layer and are not pip-installed locally. Everything else —
# iam_strategy, route_permissions, policy_generator, permissions, models — is the
# real module, so the handler genuinely enforces the service capability check.
# ---------------------------------------------------------------------------

_LEAF_STUBS = ("jwt", "cachetools")
# Modules to force a fresh import of, so the handler binds to REAL strategies
# (a prior test may have imported ``handler`` with stubbed strategies and left it
# cached in sys.modules).
_FRESH = [
    "handler",
    "avp_client",
    "strategies",
    "strategies.base",
    "strategies.api_key_strategy",
    "strategies.iam_strategy",
    "strategies.jwt_strategy",
]

_saved: dict[str, types.ModuleType | None] = {}
for _name in list(_LEAF_STUBS) + _FRESH:
    _saved[_name] = sys.modules.get(_name)

for _name in _LEAF_STUBS:
    if _saved[_name] is None:
        _stub = types.ModuleType(_name)
        _stub.__dict__.setdefault("__getattr__", lambda name: MagicMock())
        sys.modules[_name] = _stub

try:
    for _name in _FRESH:
        sys.modules.pop(_name, None)
    import handler as _authorizer_handler  # noqa: E402
    from strategies.iam_strategy import IAMStrategy  # noqa: E402

    from models import (  # noqa: E402
        AuthStrategy,
        Decision,
        InvalidSignatureError,
        Principal,
        PrincipalType,
    )
finally:
    # Restore original sys.modules state so later tests in the session see the
    # environment they expect. Our captured ``_authorizer_handler`` reference
    # still points at the real, freshly-imported module objects.
    for _name, _orig in _saved.items():
        if _orig is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _orig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Method ARN parsed by the handler as GET /users/u-1 → required perm "users:read".
_METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/users/u-1"


def _iam_strategy() -> IAMStrategy:
    """Return the real IAMStrategy instance from the handler's strategy list."""
    for strat in _authorizer_handler.STRATEGIES:
        if isinstance(strat, IAMStrategy):
            return strat
    raise AssertionError("IAMStrategy not present in handler.STRATEGIES")


_ACCOUNT = "123456789012"
_API_HOST = "abc123.execute-api.us-east-1.amazonaws.com"
#: What a signed service request carries since signed service identity: the identity proof
#: (redeemed by the fake verifier below) and the Host it is verified for.
_SIGNED_HEADERS = {"Host": _API_HOST, "X-ML-Identity-Proof": "Action=GetCallerIdentity&test"}
_REQUEST_CONTEXT = {"accountId": _ACCOUNT, "identity": {"sourceIp": "10.0.0.1"}}


@pytest.fixture(autouse=True)
def _signed_users_service():
    """The handler's IAM strategy sees a verified role bound to ``users-service``.

    These tests are about capability enforcement and audit, not identity; the
    signed-identity rules themselves are pinned in the authorizer's own
    ``tests/test_iam_strategy.py`` / ``test_identity_proof.py``.
    """
    from caller_binding import CallerBinding  # noqa: PLC0415
    from identity_proof import VerifiedCaller  # noqa: PLC0415

    caller = VerifiedCaller(
        _ACCOUNT,
        f"arn:aws:sts::{_ACCOUNT}:assumed-role/test-users-role/fn",
        "test-users-role",
        "fn",
    )

    class _Verifier:
        def verify(self, proof, *, audience):
            return caller

    class _Bindings:
        def resolve(self, _caller):
            return CallerBinding(role_name="test-users-role", service_ids=("users-service",))

    strat = _iam_strategy()
    with (
        patch.object(strat, "_verifier", _Verifier()),
        patch.object(strat, "_bindings", _Bindings()),
    ):
        yield


def _service_event(*, method_arn: str = _METHOD_ARN) -> dict:
    """A REQUEST-authorizer event for a signed service caller."""
    return {
        "type": "REQUEST",
        "methodArn": method_arn,
        "headers": {
            "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../20260707/us-east-1/execute-api",
            "X-Source-Service": "UsersService",
            "X-Tenant-ID": "tenant-1",
            **_SIGNED_HEADERS,
        },
        "requestContext": dict(_REQUEST_CONTEXT),
    }


def _service_identity(allowed_actions: list[str], *, allow_on_behalf_of: bool = False) -> MagicMock:
    """A ServiceIdentity stand-in with the given configured capabilities."""
    return MagicMock(
        allowed_actions=allowed_actions,
        rate_limit={"requestsPerMinute": 1000},
        allow_on_behalf_of=allow_on_behalf_of,
    )


def _effects(response: dict) -> list[str]:
    """Extract policy statement Effect(s) from an authorizer response dict."""
    statements = response["policyDocument"]["Statement"]
    return [s["Effect"] for s in statements]


@pytest.fixture
def lambda_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.aws_request_id = "req-1"
    return ctx


# ---------------------------------------------------------------------------
# AC #3 — a service is now capability-scoped (the removed-skip regression lock)
# ---------------------------------------------------------------------------


class TestServiceCapabilityEnforcement:
    def test_service_with_capability_is_allowed(self, lambda_ctx):
        """A service whose allowed_actions cover the route's required capability
        (users:read for GET /users/*) is allowed through."""
        strat = _iam_strategy()
        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            response = _authorizer_handler.handler(_service_event(), lambda_ctx)

        assert _effects(response) == ["Allow"]

    def test_service_without_capability_is_denied(self, lambda_ctx):
        """A service lacking the required capability (unknown service → []) is
        DENIED. This is the load-bearing AC #3 behaviour: the handler no longer
        skips the route-permission check for SERVICE principals."""
        strat = _iam_strategy()
        with patch.object(strat, "_get_service_identity", return_value=_service_identity([])):
            response = _authorizer_handler.handler(_service_event(), lambda_ctx)

        # ForbiddenError → generate_deny → Deny policy (not an Allow).
        assert _effects(response) == ["Deny"]

    def test_service_wrong_capability_is_denied(self, lambda_ctx):
        """A service configured for a DIFFERENT capability (teams:read) is denied
        on a users:read route — capability scoping is real, not all-or-nothing."""
        strat = _iam_strategy()
        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["teams:read"])
        ):
            response = _authorizer_handler.handler(_service_event(), lambda_ctx)

        assert _effects(response) == ["Deny"]

    def test_service_action_wildcard_is_allowed(self, lambda_ctx):
        """A service configured with users:* is allowed on users:read."""
        strat = _iam_strategy()
        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:*"])
        ):
            response = _authorizer_handler.handler(_service_event(), lambda_ctx)

        assert _effects(response) == ["Allow"]

    @pytest.mark.parametrize("route", ["source-renditions", "media-timeline"])
    def test_a_live_source_node_capability_opens_its_routes(self, lambda_ctx, route):
        """``assets.live-sources:write`` is the one alternative capability of the
        renditions and media-timeline routes (ROUTE_ALTERNATIVE_PERMISSIONS)."""
        strat = _iam_strategy()
        arn = f"arn:aws:execute-api:us-east-1:123456789012:abc123/prod/PUT/assets/a-1/{route}"
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(["assets.live-sources:write"]),
        ):
            response = _authorizer_handler.handler(_service_event(method_arn=arn), lambda_ctx)

        assert _effects(response) == ["Allow"]

    def test_the_alternative_opens_no_other_route(self, lambda_ctx):
        strat = _iam_strategy()
        arn = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/PUT/assets/a-1"
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(["assets.live-sources:write"]),
        ):
            response = _authorizer_handler.handler(_service_event(method_arn=arn), lambda_ctx)

        assert _effects(response) == ["Deny"]

    def _on_behalf_event(self, permissions: str) -> dict:
        """A service event carrying a signature-covered on-behalf-of actor."""
        event = _service_event()
        event["headers"]["Authorization"] = (
            "AWS4-HMAC-SHA256 Credential=AKIA.../20260707/us-east-1/execute-api, "
            "SignedHeaders=host;x-on-behalf-of-permissions;x-on-behalf-of-user;"
            "x-source-service;x-tenant-id, Signature=abc"
        )
        event["headers"]["X-On-Behalf-Of-User"] = "user-789"
        event["headers"]["X-On-Behalf-Of-Permissions"] = permissions
        return event

    def test_actor_wildcard_intersects_through_the_one_matcher(self, lambda_ctx):
        """An actor holding ``*:*`` is granted every non-platform ceiling action.

        The intersection must use the platform's single permission matcher —
        literal string equality denied every admin, because ``*:*`` carries no
        literal ``users:read`` string yet grants it. Found live: an admin's
        import failed FORBIDDEN on its first destination call while a
        plain-permission user's would have succeeded.
        """
        strat = _iam_strategy()
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(["users:read"], allow_on_behalf_of=True),
        ):
            response = _authorizer_handler.handler(self._on_behalf_event("*:*"), lambda_ctx)

        assert _effects(response) == ["Allow"]

    def test_actor_without_the_capability_still_floors_the_ceiling(self, lambda_ctx):
        """The intersection still floors: an actor holding only teams:read gets
        nothing from a users:read ceiling — the wildcard fix must not widen the
        no-wildcard case."""
        strat = _iam_strategy()
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(["users:read"], allow_on_behalf_of=True),
        ):
            response = _authorizer_handler.handler(self._on_behalf_event("teams:read"), lambda_ctx)

        assert _effects(response) == ["Deny"]

    def test_actor_wildcard_never_grants_platform_ceiling_actions(self, lambda_ctx):
        """The platform carve-out survives the intersection: ``*:*`` does not
        unlock a ``platform.*`` ceiling action (the matcher's own rule)."""
        strat = _iam_strategy()
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(["platform.users:read"], allow_on_behalf_of=True),
        ):
            response = _authorizer_handler.handler(self._on_behalf_event("*:*"), lambda_ctx)

        # users:read (the route's requirement) is not in the effective set:
        # the only ceiling action is platform-namespaced and *:* cannot grant it.
        assert _effects(response) == ["Deny"]

    def test_a_service_not_flagged_for_it_cannot_act_on_behalf_of_a_user(self, lambda_ctx):
        """Only a SERVICE# record with ``allowOnBehalfOf`` may name a human actor;
        any other service naming one is refused outright, not run as itself."""
        strat = _iam_strategy()
        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            with pytest.raises(Exception, match="Unauthorized"):
                _authorizer_handler.handler(self._on_behalf_event("*:*"), lambda_ctx)


class TestOnBehalfOfActorContext:
    """The acting user's teams and tenant-admin flag, relayed by an on-behalf-of service."""

    def _event(self, *, permissions="users:read", extra=None, signed_extra=None) -> dict:
        event = _service_event()
        names = ["host", "x-on-behalf-of-permissions", "x-on-behalf-of-user", "x-source-service"]
        names += ["x-tenant-id", *(signed_extra if signed_extra is not None else [])]
        event["headers"]["Authorization"] = (
            "AWS4-HMAC-SHA256 Credential=AKIA.../20260707/us-east-1/execute-api, "
            f"SignedHeaders={';'.join(sorted(names))}, Signature=abc"
        )
        event["headers"]["X-On-Behalf-Of-User"] = "user-789"
        event["headers"]["X-On-Behalf-Of-Permissions"] = permissions
        event["headers"].update(extra or {})
        return event

    def _call(self, lambda_ctx, event, *, ceiling, flagged=True):
        strat = _iam_strategy()
        with patch.object(
            strat,
            "_get_service_identity",
            return_value=_service_identity(ceiling, allow_on_behalf_of=flagged),
        ):
            return _authorizer_handler.handler(event, lambda_ctx)

    def test_signed_teams_reach_the_request_context(self, lambda_ctx):
        event = self._event(
            extra={"X-On-Behalf-Of-Teams": "team-a, team-b,team-a"},
            signed_extra=["x-on-behalf-of-teams"],
        )
        response = self._call(lambda_ctx, event, ceiling=["users:read"])
        assert _effects(response) == ["Allow"]
        assert response["context"]["teams"] == "team-a,team-b"
        assert response["context"]["userId"] == "user-789"

    def test_no_teams_header_means_no_teams(self, lambda_ctx):
        response = self._call(lambda_ctx, self._event(), ceiling=["users:read"])
        assert response["context"]["teams"] == ""

    def test_unsigned_teams_are_refused(self, lambda_ctx):
        event = self._event(extra={"X-On-Behalf-Of-Teams": "team-a"})
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, event, ceiling=["users:read"])

    @pytest.mark.parametrize("value", ["team a", "team-a;drop", "a" * 129, "-lead"])
    def test_malformed_team_ids_are_refused(self, lambda_ctx, value):
        event = self._event(
            extra={"X-On-Behalf-Of-Teams": value}, signed_extra=["x-on-behalf-of-teams"]
        )
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, event, ceiling=["users:read"])

    def test_too_many_teams_are_refused(self, lambda_ctx):
        teams = ",".join(f"team-{i}" for i in range(51))
        event = self._event(
            extra={"X-On-Behalf-Of-Teams": teams}, signed_extra=["x-on-behalf-of-teams"]
        )
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, event, ceiling=["users:read"])

    def test_a_service_not_flagged_for_actors_cannot_relay_teams(self, lambda_ctx):
        event = self._event(
            extra={"X-On-Behalf-Of-Teams": "team-a"}, signed_extra=["x-on-behalf-of-teams"]
        )
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, event, ceiling=["users:read"], flagged=False)

    def test_context_without_an_actor_is_refused(self, lambda_ctx):
        event = _service_event()
        event["headers"]["X-On-Behalf-Of-Teams"] = "team-a"
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, event, ceiling=["users:read"])

    def test_the_admin_flag_adds_collections_admin_within_the_ceiling(self, lambda_ctx):
        event = self._event(
            extra={"X-On-Behalf-Of-Admin": "true"}, signed_extra=["x-on-behalf-of-admin"]
        )
        response = self._call(lambda_ctx, event, ceiling=["users:read", "collections:admin"])
        assert _effects(response) == ["Allow"]
        assert response["context"]["permissions"].split(",") == ["users:read", "collections:admin"]

    def test_the_admin_flag_adds_nothing_beyond_the_ceiling(self, lambda_ctx):
        event = self._event(
            extra={"X-On-Behalf-Of-Admin": "true"}, signed_extra=["x-on-behalf-of-admin"]
        )
        response = self._call(lambda_ctx, event, ceiling=["users:read"])
        assert response["context"]["permissions"] == "users:read"

    def test_no_admin_flag_leaves_collections_admin_out_even_when_the_ceiling_holds_it(
        self, lambda_ctx
    ):
        response = self._call(
            lambda_ctx, self._event(), ceiling=["users:read", "collections:admin"]
        )
        assert response["context"]["permissions"] == "users:read"

    def test_an_unsigned_or_malformed_admin_flag_is_refused(self, lambda_ctx):
        unsigned = self._event(extra={"X-On-Behalf-Of-Admin": "true"})
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, unsigned, ceiling=["users:read", "collections:admin"])
        malformed = self._event(
            extra={"X-On-Behalf-Of-Admin": "yes"}, signed_extra=["x-on-behalf-of-admin"]
        )
        with pytest.raises(Exception, match="Unauthorized"):
            self._call(lambda_ctx, malformed, ceiling=["users:read", "collections:admin"])


# ---------------------------------------------------------------------------
# AC #1 — the allowed service principal reaches the downstream context as a
# service (principalType=service / authStrategy=iam), end-to-end through handler.
# ---------------------------------------------------------------------------


class TestServiceContextPassthroughEndToEnd:
    def test_allowed_service_context_marks_service_principal(self, lambda_ctx):
        strat = _iam_strategy()
        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            response = _authorizer_handler.handler(_service_event(), lambda_ctx)

        context = response["context"]
        assert context["principalType"] == "service"
        assert context["authStrategy"] == "iam"
        assert context["tenantId"] == "tenant-1"
        # The authorizer principal id is the resolved service id.
        assert response["principalId"] == "users-service"

    def test_resolved_principal_is_service_type(self, lambda_ctx):
        """Sanity: the strategy resolves a SERVICE PrincipalType from the header.

        ``X-Tenant-ID`` is now mandatory on a service call — the previous
        ``or "system"`` default resolved an omitted header to a reserved
        partition id, so it was removed and an absent tenant fails closed.
        """
        strat = _iam_strategy()
        import asyncio

        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            principal = asyncio.run(
                strat.authenticate(
                    {
                        "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
                        "x-source-service": "UsersService",
                        "x-tenant-id": "tenant-1",
                        **_SIGNED_HEADERS,
                    },
                    request_context=dict(_REQUEST_CONTEXT),
                )
            )
        assert principal.principal_type == PrincipalType.SERVICE
        assert principal.tenant_id == "tenant-1"

    def test_service_call_without_tenant_is_denied(self, lambda_ctx):
        """An omitted ``X-Tenant-ID`` fails closed instead of defaulting.

        Regression guard for the removed ``or "system"`` fallback: ``system`` is a
        reserved partition owner (the shipped template library) and is
        service-write-only, so reaching it by omission was a privilege bug.
        """
        strat = _iam_strategy()
        import asyncio

        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            with pytest.raises(InvalidSignatureError, match="explicit X-Tenant-ID"):
                asyncio.run(
                    strat.authenticate(
                        {
                            "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
                            "x-source-service": "UsersService",
                            **_SIGNED_HEADERS,
                        },
                        request_context=dict(_REQUEST_CONTEXT),
                    )
                )

    @pytest.mark.parametrize("reserved", ["system", "SYSTEM", "System", "platform", "PLATFORM"])
    def test_reserved_tenant_ids_are_refused_in_any_casing(self, reserved, lambda_ctx):
        """A service may not name a reserved partition owner, whatever the casing."""
        strat = _iam_strategy()
        import asyncio

        with patch.object(
            strat, "_get_service_identity", return_value=_service_identity(["users:read"])
        ):
            with pytest.raises(InvalidSignatureError, match="reserved"):
                asyncio.run(
                    strat.authenticate(
                        {
                            "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
                            "x-source-service": "UsersService",
                            "x-tenant-id": reserved,
                            **_SIGNED_HEADERS,
                        },
                        request_context=dict(_REQUEST_CONTEXT),
                    )
                )


# ---------------------------------------------------------------------------
# AC #2 — audit attribution: a service action is recorded per-principal (the
# audit seam), not as a blank / "system" actor.
# ---------------------------------------------------------------------------


class TestServiceAuditAttribution:
    def test_audit_event_records_service_principal(self):
        """_log_audit_event records principal.type=service / id / authStrategy=iam
        so the audit trail attributes the action to the service, not 'unknown'."""
        principal = Principal(
            principalType=PrincipalType.SERVICE,
            principalId="users-service",
            tenantId="tenant-1",
            groups=[],
            permissions=["users:read"],
            authStrategy=AuthStrategy.IAM,
        )
        with patch.object(_authorizer_handler.logger, "info") as mock_info:
            _authorizer_handler._log_audit_event(
                principal=principal,
                action="users:read",
                resource=_METHOD_ARN,
                decision=Decision.ALLOW,
                reasons=[],
                correlation_id="corr-1",
                request_id="req-1",
                duration_ms=5,
            )

        audit = _find_audit_payload(mock_info)
        assert audit["principal"]["type"] == "service"
        assert audit["principal"]["id"] == "users-service"
        assert audit["principal"]["authStrategy"] == "iam"
        assert audit["tenantId"] == "tenant-1"
        assert audit["eventType"] == "AUTHORIZATION_DECISION"

    def test_failed_auth_records_unknown_principal(self):
        """With no principal (auth failure) the audit event is an
        AUTHENTICATION_FAILURE with an 'unknown' actor — the fail-closed default."""
        with patch.object(_authorizer_handler.logger, "info") as mock_info:
            _authorizer_handler._log_audit_event(
                principal=None,
                action="authenticate",
                resource=_METHOD_ARN,
                decision=Decision.DENY,
                reasons=["nope"],
                correlation_id="corr-1",
                request_id="req-1",
                duration_ms=1,
            )

        audit = _find_audit_payload(mock_info)
        assert audit["principal"]["type"] == "unknown"
        assert audit["eventType"] == "AUTHENTICATION_FAILURE"


def _find_audit_payload(mock_info) -> dict:
    """Extract the ``audit`` dict from the logger.info(..., extra={"audit": ...}) call."""
    for call in mock_info.call_args_list:
        extra = call.kwargs.get("extra", {})
        if "audit" in extra:
            return extra["audit"]
    raise AssertionError("No audit event was logged")
