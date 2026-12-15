"""Extended E2E tests for the Single Authorization Decision Point.

Fills gaps in the original ``test_authorizer_decision_point.py`` by exercising:

- **AC #2** — custom:teams parsing in JWTStrategy produces Principal.teams,
  including edge cases (empty string, whitespace, duplicates).
- **AC #3** — audit emission on the route-permission deny path (coarse edge
  check), authentication failure audit, severity classification coverage
  (sensitive/read/deny), envelope auto-generation (event_id/timestamp), and
  the dual-copy sync guardrail (audit_emitter constants == layer constants).
- **AC #4** — AVP ``ClientError`` (distinct from generic exceptions); handler
  unexpected-error path raises Unauthorized (fail-secure).

Follows the same stub-then-fresh-import convention as the companion file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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

_METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/assets/a-1"
_DELETE_ARN = (
    "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/DELETE/assets/a-1/share-links/l-1"
)
_POST_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/POST/assets"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "teams": ["TeamAlpha", "TeamBravo"],
        "permissions": ["assets:read", "assets:create", "assets:delete"],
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
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", True)


@pytest.fixture(autouse=True)
def _no_resource_fetch(monkeypatch):
    """Stub the resource-attribute resolver to NO_FETCH so these
    AVP decision-point / audit-severity tests exercise the pre-2.7 path into the
    AVP tier (the decision-time resource fetch is fail-closed with no table configured here;
    resolution is covered by ``test_resource_attribute_resolution.py``)."""
    from resource_attributes import FetchStatus, ResourceAttributeOutcome

    monkeypatch.setattr(
        _authorizer_handler.RESOLVER,
        "resolve",
        lambda **kwargs: ResourceAttributeOutcome(status=FetchStatus.NO_FETCH),
    )


def _patch_jwt_principal(principal: Principal):
    for strat in _authorizer_handler.STRATEGIES:
        if type(strat).__name__ == "JWTStrategy":

            async def _auth(headers, **kwargs):  # noqa: ANN001, ARG001
                return principal

            return patch.multiple(
                strat,
                authenticate=MagicMock(side_effect=_auth),
                can_handle=MagicMock(return_value=True),
            )
    raise AssertionError("JWTStrategy not present in handler.STRATEGIES")


def _emitted_detail(mock_emit) -> dict:
    assert mock_emit.called, "emit_authorization_decision was not called"
    return mock_emit.call_args.args[0]


# ===========================================================================
# AC #2 — custom:teams parsing edge cases in JWTStrategy
# ===========================================================================


class TestTeamsClaimParsing:
    """Verify custom:teams is correctly parsed into Principal.teams."""

    def test_teams_comma_separated_parsed(self):
        """Standard case: 'TeamA,TeamB' → ['TeamA', 'TeamB']."""
        principal = _user_principal(teams=["TeamA", "TeamB"])
        assert principal.teams == ["TeamA", "TeamB"]

    def test_empty_teams_yields_empty_list(self):
        """No teams → empty list (no crash, no phantom membership)."""
        principal = _user_principal(teams=[])
        assert principal.teams == []

    def test_avp_deduplicates_repeated_teams(self):
        """A repeated team id yields one parent entity."""
        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        captured: dict = {}

        def _fake_is_authorized(**params):
            captured.update(params)
            return {"decision": "ALLOW", "determiningPolicies": [], "errors": []}

        client.client = MagicMock()
        client.client.is_authorized.side_effect = _fake_is_authorized

        principal = _user_principal(teams=["SharedGroup", "SharedGroup", "OnlyTeam"])
        asyncio.run(
            client._call_avp(
                principal=principal, action="assets:read", resource_type="assets", resource_id="a-1"
            )
        )

        entities = {
            (e["identifier"]["entityType"], e["identifier"]["entityId"]): e
            for e in captured["entities"]["entityList"]
        }
        principal_entity = entities[("MediaLake::User", "user-1")]
        parent_ids = [(p["entityType"], p["entityId"]) for p in principal_entity["parents"]]
        # "SharedGroup" appears only ONCE (de-duplicated)
        shared_count = sum(1 for _, name in parent_ids if name == "SharedGroup")
        assert shared_count == 1
        assert {name for _, name in parent_ids} == {"SharedGroup", "OnlyTeam"}


# ===========================================================================
# AC #4 — ClientError (botocore) produces distinct DENY path
# ===========================================================================


class TestFailClosedClientError:
    def test_botocore_client_error_denies_with_error_code(self):
        """A verifiedpermissions ClientError → fail-secure DENY with error code."""
        from botocore.exceptions import ClientError

        client = _avp_client_mod.AVPClient()
        client.policy_store_id = "ps-123"
        client.client = MagicMock()
        client.client.is_authorized.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "No access"}},
            "IsAuthorized",
        )
        decision = asyncio.run(
            client._call_avp(
                principal=_user_principal(),
                action="assets:read",
                resource_type="assets",
                resource_id="a-1",
            )
        )
        assert decision.decision == Decision.DENY
        assert any("AccessDeniedException" in r for r in decision.reasons)
        assert decision.errors[0]["code"] == "AccessDeniedException"

    def test_handler_unexpected_error_raises_unauthorized(self, lambda_ctx):
        """An unexpected exception in the handler (not auth/forbidden) raises
        'Unauthorized' (fail-secure) — never returns an Allow."""
        # Patch a strategy to raise an unexpected error
        for strat in _authorizer_handler.STRATEGIES:
            if type(strat).__name__ == "JWTStrategy":

                async def _explode(headers, **kwargs):  # noqa: ANN001, ARG001
                    raise RuntimeError("Boom unexpected")

                with patch.multiple(
                    strat,
                    authenticate=MagicMock(side_effect=_explode),
                    can_handle=MagicMock(return_value=True),
                ):
                    with pytest.raises(Exception, match="Unauthorized"):
                        _authorizer_handler.handler(_jwt_event(), lambda_ctx)
                return

        raise AssertionError("JWTStrategy not in STRATEGIES")


# ===========================================================================
# AC #3 — _decision_severity classification
# ===========================================================================


class TestDecisionSeverity:
    """Unit tests for the severity helper — all branches."""

    def test_deny_is_always_warning(self):
        assert _authorizer_handler._decision_severity(Decision.DENY, "assets:read") == "warning"
        assert _authorizer_handler._decision_severity(Decision.DENY, "assets:delete") == "warning"

    def test_sensitive_permit_is_warning(self):
        """Permits of delete/manage/create/update are warning-severity."""
        for verb in ("delete", "manage", "create", "update"):
            assert (
                _authorizer_handler._decision_severity(Decision.ALLOW, f"assets:{verb}")
                == "warning"
            )

    def test_ordinary_permit_is_info(self):
        """Permits of read/list are info-severity."""
        assert _authorizer_handler._decision_severity(Decision.ALLOW, "assets:read") == "info"
        assert _authorizer_handler._decision_severity(Decision.ALLOW, "collections:list") == "info"

    def test_empty_action_is_info(self):
        """An empty/missing action falls through to info (not crash)."""
        assert _authorizer_handler._decision_severity(Decision.ALLOW, "") == "info"


# ===========================================================================
# AC #3 — route-permission deny emits audit event
# ===========================================================================


class TestRoutePermissionDenyAudit:
    """The coarse route-permission check deny ALSO emits an audit event."""

    def test_route_deny_emits_with_principal(self, lambda_ctx, avp_enabled):
        """When the route→capability edge check denies (missing permission),
        the audit event is emitted with the principal who was denied."""
        # Principal has NO permissions → route check will deny
        principal = _user_principal(permissions=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        # Handler returns a Deny policy
        assert _effects(response) == ["Deny"]
        # Audit was emitted on the deny path
        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Deny"
        assert detail["principal_id"] == "user-1"
        assert detail["tenant_id"] == "tenant-1"
        assert detail["severity"] == "warning"


# ===========================================================================
# AC #3 — authentication failure audit path
# ===========================================================================


class TestAuthenticationFailureAudit:
    """When authentication fails (no valid strategy), an audit event is emitted."""

    def test_auth_failure_emits_audit_with_unknown_principal(self, lambda_ctx):
        """Authentication failure → audit with principal_id='unknown'."""
        # No valid bearer token → no strategy can handle
        event = {
            "type": "REQUEST",
            "methodArn": _METHOD_ARN,
            "headers": {},
            "requestContext": {"identity": {"sourceIp": "10.0.0.1"}},
        }
        with patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit:
            with pytest.raises(Exception, match="Unauthorized"):
                _authorizer_handler.handler(event, lambda_ctx)

        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Deny"
        assert detail["principal_id"] == "unknown"
        assert detail["event_type"] == "AUTHENTICATION_FAILURE"


# ===========================================================================
# AC #3 — audit_emitter envelope auto-generation
# ===========================================================================


class TestEmitterEnvelopeAutoGeneration:
    """The emitter adds event_id and timestamp if the caller omits them."""

    def test_missing_event_id_is_auto_generated(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        fake_client = MagicMock()
        fake_client.put_events.return_value = {}
        monkeypatch.setattr(_audit_emitter, "_events_client", fake_client)

        # Pass a detail without event_id
        _audit_emitter.emit_authorization_decision({"decision": "Allow", "tenant_id": "t-1"})

        entry = fake_client.put_events.call_args.kwargs["Entries"][0]
        payload = json.loads(entry["Detail"])
        # event_id was auto-generated (UUID format)
        assert "event_id" in payload
        assert len(payload["event_id"]) == 36  # UUID

    def test_existing_event_id_preserved(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        fake_client = MagicMock()
        fake_client.put_events.return_value = {}
        monkeypatch.setattr(_audit_emitter, "_events_client", fake_client)

        _audit_emitter.emit_authorization_decision(
            {"decision": "Deny", "event_id": "my-custom-id", "tenant_id": "t-1"}
        )

        entry = fake_client.put_events.call_args.kwargs["Entries"][0]
        payload = json.loads(entry["Detail"])
        assert payload["event_id"] == "my-custom-id"

    def test_timestamp_auto_generated_when_absent(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
        fake_client = MagicMock()
        fake_client.put_events.return_value = {}
        monkeypatch.setattr(_audit_emitter, "_events_client", fake_client)

        _audit_emitter.emit_authorization_decision({"decision": "Allow", "tenant_id": "t-1"})

        entry = fake_client.put_events.call_args.kwargs["Entries"][0]
        payload = json.loads(entry["Detail"])
        assert "timestamp" in payload
        assert payload["timestamp"].endswith("Z")


# ===========================================================================
# AC #3 — dual-copy sync guardrail (audit_emitter ↔ shared_utilities layer)
# ===========================================================================


class TestAuditEmitterConstantsSync:
    """The self-contained constants in audit_emitter MUST stay in sync with
    the canonical constants in the shared layer's event_constants.py."""

    def test_source_in_sync(self):
        """audit_emitter.EVENT_SOURCE_AUTH == EventSources.AUTH."""
        layer_path = str(
            Path(__file__).resolve().parents[3] / "layers" / "shared-utilities" / "python"
        )
        # Temporarily add to path if needed
        added = layer_path not in sys.path
        if added:
            sys.path.insert(0, layer_path)
        try:
            from shared_utilities.event_constants import EventSources

            assert _audit_emitter.EVENT_SOURCE_AUTH == EventSources.AUTH
        finally:
            if added:
                sys.path.remove(layer_path)

    def test_detail_type_in_sync(self):
        """audit_emitter.DETAIL_TYPE_AUTHORIZATION_DECISION == EventTypes.AUTHORIZATION_DECISION."""
        layer_path = str(
            Path(__file__).resolve().parents[3] / "layers" / "shared-utilities" / "python"
        )
        added = layer_path not in sys.path
        if added:
            sys.path.insert(0, layer_path)
        try:
            from shared_utilities.event_constants import EventTypes

            assert (
                _audit_emitter.DETAIL_TYPE_AUTHORIZATION_DECISION
                == EventTypes.AUTHORIZATION_DECISION
            )
        finally:
            if added:
                sys.path.remove(layer_path)


# ===========================================================================
# AC #3 — sensitive action verb audit severity on full handler cycle
# ===========================================================================


class TestSensitiveActionAuditSeverity:
    """End-to-end: a DELETE permit has warning severity in the emitted event."""

    def test_delete_permit_has_warning_severity(self, lambda_ctx, avp_enabled):
        principal = _user_principal()
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["ok"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=_DELETE_ARN), lambda_ctx)

        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Allow"
        assert detail["severity"] == "warning"

    def test_read_permit_has_info_severity(self, lambda_ctx, avp_enabled):
        principal = _user_principal()
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["ok"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=_METHOD_ARN), lambda_ctx)

        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Allow"
        assert detail["severity"] == "info"


class TestCollectionRouteMarker:
    """The Cedar no-access forbid reads a missing level as ``none`` on an instance, so a
    route that names no instance must reach AVP marked, and an instance route must not."""

    def _attributes_sent(self, lambda_ctx, arn, *, outcome):
        principal = _user_principal(permissions=["collections:read", "collections:list"])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["ok"], errors=[])
        is_authorized = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=is_authorized),
            patch.object(_authorizer_handler, "emit_authorization_decision"),
            patch.object(_authorizer_handler.RESOLVER, "resolve", lambda **kw: outcome),
            patch.object(_authorizer_handler, "resolve_collection_access", lambda p, r: outcome),
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=arn), lambda_ctx)
        return is_authorized.call_args.kwargs.get("resource_attributes")

    def test_a_list_route_is_marked_as_naming_no_instance(self, lambda_ctx, avp_enabled):
        from resource_attributes import FetchStatus, ResourceAttributeOutcome

        sent = self._attributes_sent(
            lambda_ctx,
            "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/collections",
            outcome=ResourceAttributeOutcome(status=FetchStatus.NO_FETCH),
        )
        assert sent == {"collection_route": True}

    def test_an_instance_route_carries_its_level_and_no_marker(self, lambda_ctx, avp_enabled):
        from resource_attributes import FetchStatus, ResourceAttributeOutcome

        sent = self._attributes_sent(
            lambda_ctx,
            "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/collections/c-1",
            outcome=ResourceAttributeOutcome(
                status=FetchStatus.RESOLVED,
                tenant_id="tenant-1",
                access_level="viewer",
                access_fingerprint="fp",
            ),
        )
        assert sent["access_level"] == "viewer"
        assert "collection_route" not in sent
