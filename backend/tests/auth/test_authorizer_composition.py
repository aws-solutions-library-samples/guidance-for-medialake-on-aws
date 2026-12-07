"""The edge-RBAC ∧ Cedar-ABAC two-tier composition, end-to-end.

The custom authorizer composes authorization from two physical tiers (PRD F2):

- **Edge RBAC tier** — the route→capability check (``permission_granted`` over
  ``custom:permissions``). Fires FIRST; a missing scope raises ``ForbiddenError``
  before AVP is ever called.
- **Cedar/AVP tier** — the in-tenant ABAC grant (tenant-isolation forbid + the
  permit policies). Fires only after the edge check passes; a Cedar DENY raises
  ``ForbiddenError``.

The composition is ``edge-RBAC-pass ∧ Cedar-ALLOW = PERMIT``: if EITHER tier
denies, the request is denied. These tests exercise the real handler wiring
(only ``AVP_CLIENT.is_authorized`` is stubbed, to inject the Cedar decision)
across the four composition outcomes, and confirm the correct audit event is
emitted on each path.

Follows the stub-then-fresh-import convention of
``test_authorizer_decision_point.py``.
"""

from __future__ import annotations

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

# GET /me → route requires NO capability (route_permissions maps ("GET","me") to
# None), so the edge tier is skipped and the decision rests SOLELY on Cedar
# (SelfAccessPolicyV2 over the UserProfile resource). The handler remaps /me/* →
# UserProfile with resource_id = principal.principal_id.
_ME_METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/me"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "groups": [],
        "teams": ["TeamAlpha"],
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
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", True)


@pytest.fixture(autouse=True)
def _no_resource_fetch(monkeypatch):
    """Stub the decision-time resource-attribute resolver to NO_FETCH.

    These tests exercise the edge+AVP COMPOSITION, not the decision-time
    resource-attribute fetch. That fetch makes a resource-scoped ABAC decision
    first resolve the resource's real owner/tenant (a DynamoDB read), which is
    fail-closed and has no table configured in this unit env. Stubbing the
    resolver to NO_FETCH restores the exact pre-2.7 path into the AVP tier these
    tests assert on; resolution itself is covered by
    ``test_resource_attribute_resolution.py``.
    """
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
# The four composition outcomes (AC #1)
# ===========================================================================


class TestTwoTierComposition:
    def test_permit_when_both_tiers_agree(self, lambda_ctx, avp_enabled):
        """edge-RBAC passes (holds assets:read) AND Cedar ALLOWs → ALLOW."""
        principal = _user_principal(permissions=["assets:read"])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["TenantMember permit"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert _effects(response) == ["Allow"]
        # Cedar tier WAS consulted (edge tier passed first).
        assert mock_avp.called

    def test_deny_when_edge_rbac_fails_before_avp(self, lambda_ctx, avp_enabled):
        """edge-RBAC rejects (missing scope) → ForbiddenError → Deny, and AVP is
        NEVER called (short-circuit at the edge tier)."""
        principal = _user_principal(permissions=[])  # no assets:read
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert _effects(response) == ["Deny"]
        # The Cedar tier is never reached — the edge tier denied first.
        assert not mock_avp.called

    def test_deny_when_edge_passes_but_cedar_denies(self, lambda_ctx, avp_enabled):
        """edge-RBAC passes BUT Cedar DENIes (e.g. cross-tenant / attr mismatch)
        → ForbiddenError → Deny. Both tiers must agree for a permit."""
        principal = _user_principal(permissions=["assets:read"])
        deny = AVPDecision(decision=Decision.DENY, reasons=["tenant-isolation forbid"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert mock_avp.called  # edge passed, so Cedar WAS consulted

    def test_deny_when_both_tiers_fail(self, lambda_ctx, avp_enabled):
        """Belt-and-suspenders: edge fails → Deny, AVP not called (same as the
        edge-only failure — the edge short-circuits regardless of Cedar)."""
        principal = _user_principal(permissions=[])
        deny = AVPDecision(decision=Decision.DENY, reasons=["would deny too"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called


# ===========================================================================
# The composition decision source is reflected in the audit event (AC #1)
# ===========================================================================


class TestCompositionAuditSource:
    def test_edge_denial_audits_the_missing_capability(self, lambda_ctx, avp_enabled):
        """An edge-tier denial emits an audit event whose reason names the missing
        capability (decision source = edge RBAC), and AVP is not consulted."""
        principal = _user_principal(permissions=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        assert not mock_avp.called
        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Deny"
        assert detail["severity"] == "warning"
        # The reason surfaces the coarse-capability (edge) denial.
        assert any("assets:read" in str(r) for r in detail["reasons"])

    def test_cedar_denial_audits_the_cedar_reason(self, lambda_ctx, avp_enabled):
        """A Cedar-tier denial emits an audit event carrying the AVP reason
        (decision source = Cedar/AVP)."""
        principal = _user_principal(permissions=["assets:read"])
        deny = AVPDecision(
            decision=Decision.DENY, reasons=["Policy tenant-isolation determined DENY"], errors=[]
        )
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
        assert any("tenant-isolation" in str(r) for r in detail["reasons"])

    def test_permit_audits_the_cedar_permit(self, lambda_ctx, avp_enabled):
        """Both tiers agree → permit; audit reflects the Cedar permit reason."""
        principal = _user_principal(permissions=["assets:read"])
        allow = AVPDecision(
            decision=Decision.ALLOW,
            reasons=["Policy TenantMemberGeneralAccess determined ALLOW"],
            errors=[],
        )
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(), lambda_ctx)

        detail = _emitted_detail(mock_emit)
        assert detail["decision"] == "Allow"
        assert detail["action"] == "assets:read"


# ===========================================================================
# The /me/* branch: NO edge capability required → Cedar is the sole gate (AC #1)
# ===========================================================================


class TestNoEdgeRequirementMeBranch:
    """``/me`` maps to ``None`` in route_permissions — the coarse-capability edge
    gate is *skipped* for it. So a /me/* request's composition degenerates to
    ``edge-no-requirement ∧ Cedar-decides``: Cedar (SelfAccessPolicyV2) is the
    sole authority. These tests lock that a /me/* request (a) always reaches AVP
    regardless of the principal's ``custom:permissions``, and (b) is permitted or
    denied strictly by the Cedar decision.
    """

    def test_me_request_reaches_avp_even_with_no_permissions(self, lambda_ctx, avp_enabled):
        """A principal with an EMPTY permission set still reaches Cedar for /me/*
        (the edge tier imposes no requirement), and a Cedar ALLOW → ALLOW."""
        principal = _user_principal(permissions=[])  # no custom:permissions at all
        allow = AVPDecision(
            decision=Decision.ALLOW, reasons=["Policy SelfAccess determined ALLOW"], errors=[]
        )
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_ME_METHOD_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        # The edge tier did NOT short-circuit — Cedar WAS consulted.
        assert mock_avp.called
        # The handler remapped /me → UserProfile with resource_id = principal id.
        call = mock_avp.call_args
        assert call.kwargs["resource_type"] == "UserProfile"
        assert call.kwargs["resource_id"] == principal.principal_id
        assert call.kwargs["action"] == "userprofile:read"

    def test_me_request_denied_when_cedar_denies(self, lambda_ctx, avp_enabled):
        """With no edge requirement, a Cedar DENY on /me/* is the sole decision →
        Deny (e.g. SelfAccessPolicyV2 not matching another user's profile)."""
        principal = _user_principal(permissions=[])
        deny = AVPDecision(
            decision=Decision.DENY, reasons=["no matching self-access permit"], errors=[]
        )
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_ME_METHOD_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert mock_avp.called


class TestSelfProfileMutationsAskForUpdate:
    """Self-profile writes reach Cedar as ``userprofile:update``.

    The STRICT schema declares UserProfile for read and update only. Sending
    ``create`` (POST) or ``delete`` (DELETE) made AVP reject the request, which the
    authorizer turns into a DENY, so every self-service write was blocked.
    """

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("POST", "me/favorites"),
            ("DELETE", "me/favorites/asset/a-1"),
            ("PUT", "me/active-tenant"),
            ("DELETE", "me/search/history"),
            ("DELETE", "notifications/n-1"),
        ],
    )
    def test_mutation_is_sent_as_update(self, lambda_ctx, avp_enabled, method, path):
        principal = _user_principal(permissions=[])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["SelfAccess"], errors=[])
        arn = f"arn:aws:execute-api:us-east-1:123456789012:abc123/prod/{method}/{path}"
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=arn), lambda_ctx)

        assert _effects(response) == ["Allow"]
        call = mock_avp.call_args
        assert call.kwargs["resource_type"] == "UserProfile"
        assert call.kwargs["resource_id"] == principal.principal_id
        assert call.kwargs["action"] == "userprofile:update"
