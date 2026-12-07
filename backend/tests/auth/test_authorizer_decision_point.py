"""Single Authorization Decision Point.

End-to-end + unit tests for the three load-bearing behaviours the story adds to
the custom authorizer (the single, authoritative, audited AVP decision point):

- **AC #2** — the AVP decision consumes the token claim contract as the
  principal's authority inputs: the AVP principal entity carries the
  claim-derived ``tenant_id`` and its parent groups derive from ``custom:teams``
  (never from the request body/params, and never from ``cognito:groups``).
- **AC #3** — every decision (permit AND deny) emits a permit/deny+reason audit
  event with the standard envelope onto the EventBridge audit bus, and the emit
  is fire-and-forget (a publish failure never changes the decision).
- **AC #4** — the AVP invocation is fail-closed: a missing policy-store id, a
  boto3/verifiedpermissions exception, and an AVP DENY all resolve to a 403
  Deny policy, never an Allow.

Follows the stub-then-fresh-import convention of
``test_authorizer_service_enforcement.py``: only the two Lambda-layer leaf deps
absent from the local venv (``jwt``, ``cachetools``) are stubbed; every real
module (handler, avp_client, audit_emitter, models, permissions,
route_permissions, policy_generator) is genuinely exercised.
"""

from __future__ import annotations

import asyncio
import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

_LEAF_STUBS = ("jwt", "cachetools")
_FRESH = [
    "handler",
    "audit_emitter",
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
    import audit_emitter as _audit_emitter  # noqa: E402
    import avp_client as _avp_client_mod  # noqa: E402
    import handler as _authorizer_handler  # noqa: E402

    from models import (  # noqa: E402
        AuthStrategy,
        AVPDecision,
        Decision,
        Principal,
        PrincipalType,
    )
finally:
    for _name, _orig in _saved.items():
        if _orig is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _orig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# GET /assets/a-1 → required route perm "assets:read"; AVP action "assets:read".
_METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/assets/a-1"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "teams": ["TeamAlpha", "TeamBravo"],
        "permissions": ["assets:read"],
        "authStrategy": AuthStrategy.JWT,
    }
    kwargs.update(overrides)
    return Principal(**kwargs)


def _jwt_event(*, method_arn: str = _METHOD_ARN) -> dict:
    return {
        "type": "REQUEST",
        "methodArn": method_arn,
        "headers": {"Authorization": "Bearer fake.jwt.token"},
        "requestContext": {"identity": {"sourceIp": "10.0.0.1"}},
    }


def _effects(response: dict) -> list[str]:
    return [s["Effect"] for s in response["policyDocument"]["Statement"]]


@pytest.fixture
def lambda_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.aws_request_id = "req-1"
    return ctx


@pytest.fixture
def avp_enabled(monkeypatch):
    """Force the handler's ENABLE_AVP_AUTHORIZATION gate ON for the test."""
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", True)


@pytest.fixture(autouse=True)
def _no_resource_fetch(monkeypatch):
    """Stub the resource-attribute resolver to NO_FETCH.

    These tests assert the AVP decision-point + audit behavior, not
    the decision-time resource fetch (which is fail-closed with no
    table in this unit env, and is covered by
    ``test_resource_attribute_resolution.py``). Stubbing to NO_FETCH restores the
    pre-2.7 path into the AVP tier — and keeps the real ``_call_avp`` error-branch
    test (``TestUnresolvedAttributeDeniesEndToEnd``-style) reaching AVP rather than
    short-circuiting at the resolver.
    """
    from resource_attributes import FetchStatus, ResourceAttributeOutcome

    monkeypatch.setattr(
        _authorizer_handler.RESOLVER,
        "resolve",
        lambda **kwargs: ResourceAttributeOutcome(status=FetchStatus.NO_FETCH),
    )


def _patch_jwt_principal(principal: Principal):
    """Patch the JWT strategy so the handler authenticates as ``principal``.

    The JWT strategy is the first entry in the handler's STRATEGIES list and is
    identified by its class name (avoids re-importing ``strategies.jwt_strategy``,
    whose ``jwt`` leaf-dep stub has already been torn down at import time)."""
    for strat in _authorizer_handler.STRATEGIES:
        if type(strat).__name__ == "JWTStrategy":

            async def _auth(headers, **kwargs):  # noqa: ANN001, ARG001
                return principal

            # can_handle must also return True for the Bearer header so the
            # handler selects this strategy.
            return patch.multiple(
                strat,
                authenticate=MagicMock(side_effect=_auth),
                can_handle=MagicMock(return_value=True),
            )
    raise AssertionError("JWTStrategy not present in handler.STRATEGIES")


# ===========================================================================
# AC #2 — the AVP decision consumes the claim contract as authority inputs
# ===========================================================================


class TestClaimDerivedPrincipalInputs:
    def test_avp_principal_entity_uses_claim_tenant_and_group_parents(self):
        """avp_client builds the AVP principal entity + parents from the
        claim-derived Principal: tenant_id attribute from the claim, and parent
        MediaLake::Group entities from custom:teams only (AC #2)."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        captured: dict = {}

        def _fake_is_authorized(**params):
            captured.update(params)
            return {"decision": "ALLOW", "determiningPolicies": [], "errors": []}

        client.client = MagicMock()
        client.client.is_authorized.side_effect = _fake_is_authorized

        principal = _user_principal()
        asyncio.run(
            client._call_avp(
                principal=principal,
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )

        # Principal entity id/tenant come from the claim-derived Principal.
        assert captured["principal"]["entityId"] == "user-1"
        entities = {
            (e["identifier"]["entityType"], e["identifier"]["entityId"]): e
            for e in captured["entities"]["entityList"]
        }
        principal_entity = entities[("MediaLake::User", "user-1")]
        assert principal_entity["attributes"]["tenant_id"] == {"string": "tenant-1"}

        # Parents are exactly the principal's teams in the active tenant.
        parent_ids = {(p["entityType"], p["entityId"]) for p in principal_entity["parents"]}
        assert parent_ids == {("MediaLake::Group", "TeamAlpha"), ("MediaLake::Group", "TeamBravo")}

        # Each parent Group entity is declared with the required tenant_id attr
        # (STRICT schema requires Group.tenant_id).
        group_alpha = entities[("MediaLake::Group", "TeamAlpha")]
        assert group_alpha["attributes"]["tenant_id"] == {"string": "tenant-1"}

    @pytest.mark.parametrize(
        ("permissions", "teams", "expected"),
        [
            (["platform.*:*", "*:*"], [], True),
            (["*:*"], [], False),
            # A team named like the old platform-admin group grants nothing.
            (["assets:read"], ["PlatformAdministrators"], False),
        ],
    )
    def test_platform_operator_attribute_comes_from_the_scope(self, permissions, teams, expected):
        """PlatformOperatorFullAccessPolicy keys on ``principal.platform_operator``,
        which only the ``platform.*:*`` scope sets."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        captured: dict = {}

        def _fake_is_authorized(**params):
            captured.update(params)
            return {"decision": "ALLOW", "determiningPolicies": [], "errors": []}

        client.client = MagicMock()
        client.client.is_authorized.side_effect = _fake_is_authorized
        asyncio.run(
            client._call_avp(
                principal=_user_principal(permissions=permissions, teams=teams),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )
        principal_entity = next(
            e
            for e in captured["entities"]["entityList"]
            if e["identifier"] == {"entityType": "MediaLake::User", "entityId": "user-1"}
        )
        assert principal_entity["attributes"]["platform_operator"] == {"boolean": expected}

    def test_no_groups_or_teams_yields_no_parents(self):
        """A principal with no groups/teams produces an empty parent list — no
        crash, and no phantom group membership."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        captured: dict = {}

        def _fake_is_authorized(**params):
            captured.update(params)
            return {"decision": "DENY", "determiningPolicies": [], "errors": []}

        client.client = MagicMock()
        client.client.is_authorized.side_effect = _fake_is_authorized

        principal = _user_principal(teams=[])
        asyncio.run(
            client._call_avp(
                principal=principal, action="assets:read", resource_type="assets", resource_id="a-1"
            )
        )
        entities = {
            (e["identifier"]["entityType"], e["identifier"]["entityId"]): e
            for e in captured["entities"]["entityList"]
        }
        assert entities[("MediaLake::User", "user-1")]["parents"] == []


# ===========================================================================
# AC #4 — fail-closed invocation: error / missing store / DENY → 403 Deny
# ===========================================================================


class TestFailClosedInvocation:
    def test_missing_policy_store_id_denies(self):
        """No AVP_POLICY_STORE_ID → DENY (never allow-by-default)."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = ""  # unset
        decision = asyncio.run(
            client._call_avp(
                principal=_user_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )
        assert decision.decision == Decision.DENY

    def test_boto3_exception_denies(self):
        """A verifiedpermissions client exception → fail-secure DENY."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        client.client = MagicMock()
        client.client.is_authorized.side_effect = RuntimeError("AVP down")
        decision = asyncio.run(
            client._call_avp(
                principal=_user_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )
        assert decision.decision == Decision.DENY
        assert decision.errors  # error captured, not silently allowed

    def test_handler_turns_avp_deny_into_403(self, lambda_ctx, avp_enabled):
        """A DENY decision from AVP becomes a Deny policy (403) at the handler."""
        principal = _user_principal()
        deny = AVPDecision(decision=Decision.DENY, reasons=["policy X denied"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ),
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)
        assert _effects(response) == ["Deny"]


# ===========================================================================
# AC #4 — a required attribute that cannot be resolved defaults to
# DENY, and the errored decision is NOT cached.
#
# This section does not cover attribute *fetching*. It adds a
# regression LOCK proving that when a required attribute is unresolved under the
# STRICT Cedar schema, ``IsAuthorized`` raises a ValidationException, ``_call_avp``
# turns it into a fail-secure DENY, and (because the decision carries errors) the
# caching layer skips it — so a transient validation error can never poison the
# cache into a stale allow/deny.
# ===========================================================================


class TestUnresolvedAttributeFailsClosed:
    """AC #4: unresolved/invalid attribute under STRICT schema → DENY.

    Decision-time attribute *resolution* (fetch + timeout + circuit-breaker) is
    tested elsewhere; this only proves the *unresolved* case denies and is not cached.
    """

    def _strict_validation_client_error(self) -> ClientError:
        """A ClientError shaped like the STRICT-schema validation failure AVP
        raises when a required attribute (e.g. resource ``tenant_id``) is absent."""
        return ClientError(
            {
                "Error": {
                    "Code": "ValidationException",
                    "Message": (
                        "failed to satisfy constraint: required attribute 'tenant_id' is missing"
                    ),
                }
            },
            "IsAuthorized",
        )

    def test_strict_validation_error_resolves_to_deny(self):
        """The real ``_call_avp`` turns a STRICT validation ClientError into a
        fail-secure DENY with reasons populated (not an exception, not an allow)."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        client.client = MagicMock()
        client.client.is_authorized.side_effect = self._strict_validation_client_error()

        decision = asyncio.run(
            client._call_avp(
                principal=_user_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )

        assert decision.decision == Decision.DENY
        assert decision.reasons  # reasons populated (surfaces the error code)
        assert any("ValidationException" in str(r) for r in decision.reasons)
        assert decision.errors  # error captured, not silently allowed

    def test_errored_decision_is_not_cached(self):
        """An errored (DENY-with-errors) decision is NOT written to either cache
        layer, so a transient STRICT validation error cannot poison the cache."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        client.client = MagicMock()
        client.client.is_authorized.side_effect = self._strict_validation_client_error()

        # Spy on both cache layers' set() — an errored decision must touch neither.
        client.memory_cache = MagicMock()
        client.memory_cache.get.return_value = None
        client.dynamodb_cache = MagicMock()
        client.dynamodb_cache.get.return_value = None

        decision = asyncio.run(
            client.is_authorized(
                principal=_user_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )

        assert decision.decision == Decision.DENY
        assert decision.errors
        # The fail-secure DENY carried errors → it must NOT be cached.
        client.memory_cache.set.assert_not_called()
        client.dynamodb_cache.set.assert_not_called()


# ===========================================================================
# AC #3 — every decision emits a permit/deny + reason audit event
# ===========================================================================


class TestAuditEmission:
    def test_permit_emits_audit_event(self, lambda_ctx, avp_enabled):
        principal = _user_principal()
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["policy Y permit"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert _effects(response) == ["Allow"]
        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Allow"
        assert detail["principal_id"] == "user-1"
        assert detail["tenant_id"] == "tenant-1"
        assert detail["action"] == "assets:read"
        assert detail["performed_by"] == "user:user-1"
        # Standard envelope fields present.
        for field in ("event_id", "correlation_id", "timestamp"):
            assert detail[field]

    def test_deny_emits_audit_event(self, lambda_ctx, avp_enabled):
        """AC #3: a DENY is audited too (the emit runs on the ForbiddenError path)."""
        principal = _user_principal()
        deny = AVPDecision(decision=Decision.DENY, reasons=["policy X denied"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Deny"
        assert detail["principal_id"] == "user-1"
        assert detail["severity"] == "warning"  # denies are warning-severity

    def test_audit_emit_failure_does_not_change_decision(self, lambda_ctx, avp_enabled):
        """Fire-and-forget: even a raising emit must NOT flip an Allow to failure.

        The handler wraps emission in try/except so an audit-publish error can
        never change the authorization outcome or fail the request."""
        principal = _user_principal()
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["ok"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ),
            patch.object(
                _authorizer_handler,
                "emit_authorization_decision",
                side_effect=RuntimeError("bus down"),
            ),
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        # Decision is unaffected by the audit-emit failure.
        assert _effects(response) == ["Allow"]


class TestEmitterFireAndForget:
    def test_emitter_swallows_put_events_failure(self, monkeypatch):
        """audit_emitter.emit_authorization_decision never raises on failure."""
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        fake_client = MagicMock()
        fake_client.put_events.side_effect = RuntimeError("bus down")
        monkeypatch.setattr(_audit_emitter, "_events_client", fake_client)
        # Must return None, not raise.
        result = _audit_emitter.emit_authorization_decision({"decision": "Allow", "tenant_id": "t"})
        assert result is None

    def test_emitter_no_bus_returns_none(self, monkeypatch):
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        assert _audit_emitter.emit_authorization_decision({"decision": "Allow"}) is None

    def test_emitter_publishes_with_auth_source_and_detail_type(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        fake_client = MagicMock()
        fake_client.put_events.return_value = {}
        monkeypatch.setattr(_audit_emitter, "_events_client", fake_client)
        _audit_emitter.emit_authorization_decision(
            {"decision": "Deny", "tenant_id": "t-1", "correlation_id": "c-1"}
        )
        entry = fake_client.put_events.call_args.kwargs["Entries"][0]
        assert entry["Source"] == "media-lake.auth"
        assert entry["DetailType"] == "AuthorizationDecision"
        assert entry["EventBusName"] == "ml-dev-events"

    _V2 = (
        "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-events/abcdefghijklmnopqrstuvwxy"
    )

    def test_emitter_publishes_to_eventsv2_when_the_arn_is_set(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        monkeypatch.setenv("EVENT_BUS_ARN", self._V2)
        v2, classic = MagicMock(), MagicMock()
        v2.put_events.return_value = {"Entries": [{"SuccessCode": "PUBLISHED"}]}
        monkeypatch.setattr(_audit_emitter, "_events_v2_client", v2)
        monkeypatch.setattr(_audit_emitter, "_events_client", classic)
        event_id = _audit_emitter.emit_authorization_decision(
            {"decision": "Deny", "tenant_id": "t-1"}
        )
        assert event_id
        kwargs = v2.put_events.call_args.kwargs
        assert kwargs["EventBusArn"] == self._V2
        meta = kwargs["Entries"][0]["SystemMetadata"]
        # A decision is telemetry: a group of one, never a shared tenant group.
        assert meta["EventGroupId"] == f"t-1:event:{event_id}"
        assert len(meta["DeduplicationId"]) == 64
        classic.put_events.assert_not_called()

    def test_emitter_falls_back_to_classic_when_v2_fails(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        monkeypatch.setenv("EVENT_BUS_ARN", self._V2)
        v2, classic = MagicMock(), MagicMock()
        v2.put_events.side_effect = RuntimeError("UnknownServiceError")
        classic.put_events.return_value = {}
        monkeypatch.setattr(_audit_emitter, "_events_v2_client", v2)
        monkeypatch.setattr(_audit_emitter, "_events_client", classic)
        assert _audit_emitter.emit_authorization_decision({"decision": "Allow", "tenant_id": "t"})
        classic.put_events.assert_called_once()

    def test_emitter_v2_rejection_returns_none(self, monkeypatch):
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        monkeypatch.setenv("EVENT_BUS_ARN", self._V2)
        v2 = MagicMock()
        v2.put_events.return_value = {"Entries": [{"ErrorCode": "AccessDenied"}]}
        monkeypatch.setattr(_audit_emitter, "_events_v2_client", v2)
        assert _audit_emitter.emit_authorization_decision({"decision": "Allow"}) is None


# ---------------------------------------------------------------------------
# Local helpers
# ---------------------------------------------------------------------------


def _emitted_detail(mock_emit) -> dict:
    assert mock_emit.called, "emit_authorization_decision was not called"
    return mock_emit.call_args.args[0]
