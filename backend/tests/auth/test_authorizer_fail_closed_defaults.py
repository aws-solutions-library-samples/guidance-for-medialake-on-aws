"""Fail-Closed Defaults, driven through the REAL edge authorizer.

The fail-closed change flips the edge authorizer's working default from ALLOW to DENY and
denies unmapped (``"NOT_FOUND"``) routes at the edge, while preserving the
deliberate permission-less (``None``) routes. These tests exercise the real
``handler.handler`` (only the AVP boundary is stubbed) and assert the generated
policy statement's ``Effect`` — proving the DENY OUTCOME, not merely the absence
of an exception (an earlier retrospective: "derive test inputs from the real upstream
component; don't mock the Deny into existence"; and an earlier lesson: verify DENY
through the real path, and prove legitimate access still ALLOWs so a mistaken
fail-closed hasn't over-denied everything).

Both AVP modes are covered explicitly — the fail-open gap this story closes is
precisely the AVP-OFF path (code default ``ENABLE_AVP_AUTHORIZATION="false"``;
the deploy sets ``"true"``).

Follows the stub-then-fresh-import convention of ``test_authorizer_composition.py``.
The ``Principal`` model is ``populate_by_name=True`` with the tenant field aliased
``tenantId`` — fixtures seed tenant via ``tenantId=`` (a ``tenant_id=`` override is
silently ignored).
"""

from __future__ import annotations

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
# Helpers / fixtures
# ---------------------------------------------------------------------------

# GET /assets/a-1 → required route perm "assets:read".
_ASSETS_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/assets/a-1"
# GET /me → route maps to None (deliberate permission-less route).
_ME_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/me"
# GET /totally/unmapped → get_required_permission returns "NOT_FOUND".
_UNMAPPED_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/totally/unmapped/route"
# A method ARN with NO resource-path segment (…/stage/GET, nothing after). The
# handler derives resource_path = "" → get_required_permission → "NOT_FOUND".
_EMPTY_PATH_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET"
# POST /tenants/t-1/members → requires the platform capability "platform.members:write".
# A genuinely PLATFORM-ONLY route (``platform.tenants:create``). Deliberately NOT
# ``POST /tenants/*/members``: membership routes are dual-path (edge
# passes a tenant admin's ``members:write``; the handler fences cross-tenant), so they
# no longer exercise the platform carve-out at the edge.
_PRIVILEGED_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/POST/tenants"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "teams": ["TeamAlpha"],
        "permissions": ["assets:read"],
        "authStrategy": AuthStrategy.JWT,
    }
    kwargs.update(overrides)
    return Principal(**kwargs)


def _jwt_event(*, method_arn: str) -> dict:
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
def avp_on(monkeypatch):
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", True)


@pytest.fixture
def avp_off(monkeypatch):
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", False)


@pytest.fixture(autouse=True)
def _no_resource_fetch(monkeypatch):
    """Stub the resource-attribute resolver to NO_FETCH.

    These tests assert the fail-closed EDGE default and the AVP-tier
    outcome, not the decision-time resource fetch. With no resource
    table configured in this unit env the real resolver would fail closed on a
    concrete resource ARN (``/assets/a-1``), masking what these tests target.
    Stubbing to NO_FETCH restores the pre-2.7 path into the AVP tier — including
    ``TestUnresolvedAttributeDeniesEndToEnd``, which must reach the real
    ``_call_avp`` STRICT-validation branch rather than short-circuit at the
    resolver. The fetch's own behavior is covered by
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


# ===========================================================================
# AC #1 — no affirmative permit reached → Deny (the flipped default)
# ===========================================================================


class TestNoPermitDeniesByDefault:
    def test_capability_route_without_scope_denies_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: a mapped capability route the principal LACKS → Deny.

        With the old default this returned ALLOW when AVP was off (the edge only
        raised on a miss but left the ALLOW default in place after… no — a miss
        always raised; the real fail-open was NOT_FOUND/None). This asserts the
        capability miss still denies under the flipped default and AVP off — i.e.
        the flip did not turn a legitimate miss into anything but a Deny.
        """
        principal = _user_principal(permissions=[])  # no assets:read
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # edge denied before AVP


# ===========================================================================
# AC #2 — unmapped ("NOT_FOUND") route → Deny, in BOTH AVP modes
# ===========================================================================


class TestUnmappedRouteDenies:
    def test_unmapped_route_denies_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: an unmapped route yields a Deny policy.

        This is the EXACT fail-open gap the fail-closed default closes: previously an unmapped
        ("NOT_FOUND") route fell through to the ALLOW default when AVP was off.
        """
        principal = _user_principal()
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        # Unmapped is denied at the edge, BEFORE AVP is ever consulted.
        assert not mock_avp.called

    def test_unmapped_route_denies_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: the same unmapped route still denies (unmapped denied before AVP)."""
        principal = _user_principal()
        # Even if AVP would somehow ALLOW, the unmapped route must deny first.
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["would allow"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # denied before the AVP block

    def test_a_wildcard_permission_does_not_rescue_an_unmapped_route(self, lambda_ctx, avp_off):
        """An unmapped route denies even for a principal holding broad wildcards.

        Stronger than the test above, which uses an ordinary principal: this pins that
        the NOT_FOUND → Deny path is decided by the route table, not by the token. A
        wildcard grant is the case where an implementation that treated "unmapped" as
        "unrestricted" would look correct in every other test — the holder of ``*`` is
        exactly who would silently reach a route nobody authorized.

        This previously targeted ``POST /internal/migrations/{id}/batch``, the IAM/SigV4-only
        migration-batch route, whose whole authorization design was this absence. That route
        was removed with the V1 migration subsystem, so the property is pinned against a
        route that does not exist at all — which is the same question asked of the table.
        """
        principal = _user_principal(permissions=["*", "assets:*", "schema:*"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # denied at the edge before AVP

    def test_unmapped_deny_audits_the_route(self, lambda_ctx, avp_off):
        """The unmapped-route DENY flows through the ForbiddenError audit path and
        the reason string surfaces the route (audit-trail check)."""
        principal = _user_principal()
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()),
            patch.object(_authorizer_handler, "emit_authorization_decision") as mock_emit,
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)

        assert mock_emit.called
        detail = mock_emit.call_args.args[0]
        assert detail["decision"] == "Deny"
        assert detail["principal_id"] == "user-1"  # authenticated principal audited
        assert any("Unmapped route" in str(r) for r in detail["reasons"])


# ===========================================================================
# AC #5 — a non-admin cannot reach a privileged OR unmapped route
# ===========================================================================


class TestNonAdminCannotReachPrivilegedOrUnmapped:
    def test_non_admin_denied_privileged_route_avp_off(self, lambda_ctx, avp_off):
        """A non-admin (no platform.* scope) hitting POST /tenants/*/members
        (requires platform.members:write) → Deny."""
        principal = _user_principal(permissions=["assets:read", "collections:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # edge RBAC denied before AVP

    def test_non_admin_denied_privileged_route_avp_on(self, lambda_ctx, avp_on):
        """Same privileged route, AVP on: the edge RBAC miss still short-circuits
        to Deny (a non-admin never reaches the AVP tier for a platform route)."""
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called

    def test_non_admin_denied_unmapped_route(self, lambda_ctx, avp_off):
        """A non-admin hitting an unmapped route → Deny (fail-closed default)."""
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)
        assert _effects(response) == ["Deny"]

    def test_non_admin_cannot_self_assign_platform_administrators(self, lambda_ctx, avp_on):
        """A non-admin cannot obtain tenant-administrators
        via any authorizer path.

        The authorizer's authority comes SOLELY from the authenticated principal's
        claims — a request body / query param cannot inject group membership. A
        principal that is NOT in PlatformAdministrators and lacks platform.* scopes
        is denied the platform membership-write route regardless of any request
        content, so it cannot grant itself the admin group.
        """
        # A non-admin whose (attacker-controlled) request cannot change its claims.
        principal = _user_principal(teams=[], permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )
        assert _effects(response) == ["Deny"]
        assert not mock_avp.called


# ===========================================================================
# Platform carve-out through the REAL handler.
#
# A tenant ``*:*`` (super-admin) principal must be DENIED a ``platform.*`` route
# in BOTH AVP modes (the carve-out is enforced at the edge RBAC gate, before
# AVP), while a principal carrying an explicit ``platform.*:*`` grant is
# ALLOWed. This proves the two-plane separation end-to-end: no principal
# attribute (``*:*`` / ``is_admin``) can reach platform authority, and the
# carve-out does not over-deny a legitimate platform admin.
# ===========================================================================


class TestPlatformCarveOutThroughHandler:
    def test_tenant_star_denied_platform_route_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: a tenant ``*:*`` (no platform grant) → Deny on the platform
        members route (requires ``platform.members:write``). The edge RBAC gate
        applies the carve-out before AVP."""
        principal = _user_principal(permissions=["*:*"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # carve-out denied at the edge, before AVP

    def test_tenant_star_denied_platform_route_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: the same tenant ``*:*`` is still denied — even if AVP would
        ALLOW, the edge carve-out short-circuits to Deny before AVP is reached."""
        principal = _user_principal(permissions=["*:*"])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["would allow"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called

    def test_explicit_platform_grant_allowed_platform_route_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: a principal with an explicit ``platform.*:*`` grant (the exact
        combo the seed gives ``tenant-administrators``: ``*:*`` + ``platform.*:*``)
        → Allow on the platform route. Proves the carve-out did not over-deny a
        genuine platform admin."""
        principal = _user_principal(permissions=["*:*", "platform.*:*"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        assert not mock_avp.called  # AVP off — edge capability grant is authoritative

    def test_explicit_platform_grant_allowed_platform_route_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: explicit ``platform.*:*`` passes the edge, and an affirmative
        AVP ALLOW yields Allow."""
        principal = _user_principal(permissions=["*:*", "platform.*:*"])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["permit"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PRIVILEGED_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        assert mock_avp.called  # edge passed → AVP consulted for the platform route


# ===========================================================================
# Regression — the flip is NOT deny-all: legitimate access still ALLOWs
# ===========================================================================


class TestLegitimateAccessStillAllows:
    def test_capability_route_with_scope_allows_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: a principal WITH the required capability on a mapped route →
        Allow. Proves the flipped default did not turn into deny-all."""
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        assert not mock_avp.called  # AVP off — edge capability grant is authoritative

    def test_capability_route_with_scope_allows_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: edge passes AND AVP ALLOWs → Allow (the affirmative AVP ALLOW
        wins over the new DENY default)."""
        principal = _user_principal(permissions=["assets:read"])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["permit"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        assert mock_avp.called

    def test_none_route_allows_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: a None route (GET /me) still reaches Allow — the sanctioned
        affirmative permit for permission-less routes keeps them working when AVP
        is off (the case the flipped default would otherwise break)."""
        principal = _user_principal(permissions=[])  # no capability at all
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ME_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        assert not mock_avp.called  # AVP off — None route granted at the edge

    def test_none_route_allows_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: a None route (GET /me) reaches Allow when Cedar (SelfAccess)
        ALLOWs — the None route still passes through the AVP block, and a
        legitimate self-service ALLOW is not spuriously denied."""
        principal = _user_principal(permissions=[])
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["SelfAccess permit"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ME_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        # The None route still consults AVP (its synthesized UserProfile action).
        assert mock_avp.called
        assert mock_avp.call_args.kwargs["resource_type"] == "UserProfile"

    def test_none_route_denied_when_cedar_denies_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: a None route is NOT unconditionally allowed — Cedar remains
        authoritative and can still DENY (proves the None affirmative-permit is
        bounded by AVP when AVP is on)."""
        principal = _user_principal(permissions=[])
        deny = AVPDecision(decision=Decision.DENY, reasons=["no self-access"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=deny)
            ),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ME_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]


# ===========================================================================
# AC #2 (edge case) — a method ARN with NO resource-path segment is unmapped
# and denied. Complements TestUnmappedRouteDenies (which uses a well-formed but
# absent multi-segment route): a truncated/malformed ARN resolves to an empty
# resource path → "NOT_FOUND" → Deny, so a request the authorizer cannot even
# resolve to a route never falls open.
# ===========================================================================


class TestEmptyResourcePathDenies:
    def test_empty_resource_path_denies_avp_off(self, lambda_ctx, avp_off):
        """AVP OFF: an ARN with no resource path (…/stage/GET) → Deny."""
        principal = _user_principal()
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock()
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_EMPTY_PATH_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called  # denied at the edge before AVP

    def test_empty_resource_path_denies_avp_on(self, lambda_ctx, avp_on):
        """AVP ON: the same no-resource-path ARN still denies (unmapped before AVP)."""
        principal = _user_principal()
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["would allow"], errors=[])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _authorizer_handler.AVP_CLIENT, "is_authorized", new=AsyncMock(return_value=allow)
            ) as mock_avp,
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_EMPTY_PATH_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not mock_avp.called


# ===========================================================================
# AC #4 (end-to-end) — an unresolved/invalid required attribute defaults to
# Deny THROUGH THE REAL HANDLER.
#
# TestUnresolvedAttributeFailsClosed in test_authorizer_decision_point.py proves
# the STRICT-validation ClientError → fail-secure DENY at the _call_avp unit
# boundary, and test_handler_turns_avp_deny_into_403 proves a *mocked* AVP DENY
# becomes a 403. Neither drives the REAL _call_avp error path all the way to the
# emitted policy Effect. Per the lesson (verify DENY through the real
# path, don't mock the Deny into existence), this closes that gap: a genuine
# STRICT validation error, surfaced by the real AVPClient._call_avp, must yield a
# Deny policy at the handler. Decision-time attribute *resolution* is tested elsewhere;
# this only proves the *unresolved* case denies end-to-end.
# ===========================================================================


class TestUnresolvedAttributeDeniesEndToEnd:
    def _strict_validation_client_error(self) -> ClientError:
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

    def test_strict_validation_error_yields_deny_policy(self, lambda_ctx, avp_on):
        """AVP ON: a required attribute unresolved under the STRICT schema makes the
        REAL _call_avp raise a ValidationException → fail-secure DENY → the handler
        emits a Deny policy (asserting the Effect, not merely absence-of-exception).
        """
        principal = _user_principal(permissions=["assets:read"])

        # Drive the REAL AVPClient._call_avp error branch: give it a policy store,
        # stub only the boto3 is_authorized boundary to raise the STRICT validation
        # ClientError, and bypass the cache layers so the call reaches _call_avp.
        real_client = _authorizer_handler.AVP_CLIENT
        with (
            _patch_jwt_principal(principal),
            patch.object(real_client, "policy_store_id", "ps-strict"),
            patch.object(real_client, "client") as mock_boto3,
            patch.object(real_client, "memory_cache") as mem,
            patch.object(real_client, "dynamodb_cache") as ddb,
        ):
            mock_boto3.is_authorized.side_effect = self._strict_validation_client_error()
            mem.get.return_value = None
            ddb.get.return_value = None

            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        # The errored fail-secure DENY must not be cached (a transient validation
        # error can never poison the cache into a stale decision).
        mem.set.assert_not_called()
        ddb.set.assert_not_called()
