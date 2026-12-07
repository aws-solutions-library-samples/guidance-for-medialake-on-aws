"""B3.2 — grants injection into the authorizer context + L4-disabled default.

Drives the REAL ``handler.handler`` (only the auth strategy + grants read are
stubbed) and asserts:
- an ALLOW response carries the serialized ``metadataGrants`` context field
  resolved from the (stubbed) permissions-table read;
- a DENY response never resolves grants (no context injected on deny);
- the injected field is the VERBATIM string the resolver returned;
- the L4 DynamoDB decision cache is disabled by default (never read/written).

Follows the stub-then-fresh-import convention of the sibling fail-closed test.
"""

from __future__ import annotations

import contextlib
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
    "grants_resolver",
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
    import grants_resolver as _grants_resolver  # noqa: E402
    import handler as _authorizer_handler  # noqa: E402

    from models import (  # noqa: E402
        AuthStrategy,
        Principal,
        PrincipalType,
    )
finally:
    for _name, _orig in _saved.items():
        if _orig is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _orig

# Pin the grants_resolver module instance the handler will import at call time
# (its ``from grants_resolver import ...`` reads sys.modules) to the SAME
# instance the tests patch — otherwise the handler re-imports a fresh module and
# our patches don't take effect.
sys.modules["grants_resolver"] = _grants_resolver


# GET /assets/a-1 → required route perm "assets:read" (an ALLOW when held).
_ASSETS_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/assets/a-1"
# GET /totally/unmapped/route → "NOT_FOUND" → fail-closed DENY.
_UNMAPPED_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/totally/unmapped/route"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "groups": [],
        "teams": ["Editors"],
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


@pytest.fixture(autouse=True)
def _avp_off(monkeypatch):
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", False)


@pytest.fixture(autouse=True)
def _no_resource_fetch(monkeypatch):
    from resource_attributes import FetchStatus, ResourceAttributeOutcome

    monkeypatch.setattr(
        _authorizer_handler.RESOLVER,
        "resolve",
        lambda **kwargs: ResourceAttributeOutcome(status=FetchStatus.NO_FETCH),
    )


@contextlib.contextmanager
def _patch_jwt_principal(principal: Principal):
    """Stub every JWTStrategy.authenticate to return *principal*."""

    async def _auth(headers, **kwargs):  # noqa: ANN001, ARG001
        return principal

    with contextlib.ExitStack() as stack:
        for strat in _authorizer_handler.STRATEGIES:
            if type(strat).__name__ == "JWTStrategy":
                stack.enter_context(patch.object(strat, "authenticate", new=_auth))
        yield


class TestGrantsInjection:
    def test_allow_injects_serialized_grants(self, lambda_ctx):
        principal = _user_principal(permissions=["assets:read"])
        grants_field = '[{"actions":["write"],"namespaces":["*"]}]'

        with (
            _patch_jwt_principal(principal),
            patch.object(
                _grants_resolver,
                "resolve_grants_context_field",
                return_value=grants_field,
            ) as mock_resolve,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        # The context carries the verbatim resolved grants under metadataGrants.
        assert response["context"]["metadataGrants"] == grants_field
        # Resolved for the authenticated principal, passing its teams through.
        mock_resolve.assert_called_once()
        _, kwargs = mock_resolve.call_args
        assert kwargs["tenant_id"] == "tenant-1"
        assert kwargs["principal_id"] == "user-1"
        assert kwargs["teams"] == ["Editors"]

    def test_deny_does_not_resolve_grants(self, lambda_ctx):
        # Unmapped route → fail-closed DENY before any grants resolution.
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(_grants_resolver, "resolve_grants_context_field") as mock_resolve,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        mock_resolve.assert_not_called()

    def test_empty_grants_field_still_injected(self, lambda_ctx):
        """A principal with no grants gets an empty-array field (not absent)."""
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(
                _grants_resolver,
                "resolve_grants_context_field",
                return_value="[]",
            ),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)
        assert _effects(response) == ["Allow"]
        assert response["context"]["metadataGrants"] == "[]"


class TestL4CacheDisabled:
    def test_l4_flag_defaults_off(self):
        """Errata B: the DynamoDB L4 decision cache is off by default."""
        import avp_client

        assert avp_client.ENABLE_L4_DECISION_CACHE is False

    def test_avp_client_skips_l4_when_flag_off(self):
        """With the flag off, ``is_authorized`` never reads/writes the L4 cache."""
        import asyncio

        import avp_client

        from models import AVPDecision, Decision

        client = avp_client.AVPClient()
        client.policy_store_id = "ps-1"
        client.memory_cache = MagicMock()
        client.memory_cache.get.return_value = None
        client.dynamodb_cache = MagicMock()

        with (
            patch.object(avp_client, "ENABLE_L4_DECISION_CACHE", False),
            patch.object(
                client,
                "_call_avp",
                new=AsyncMock(
                    return_value=AVPDecision(decision=Decision.ALLOW, reasons=[], errors=[])
                ),
            ),
        ):
            asyncio.run(
                client.is_authorized(
                    principal=_user_principal(),
                    action="assets:read",
                    resource_type="assets",
                    resource_id="a-1",
                )
            )
        client.dynamodb_cache.get.assert_not_called()
        client.dynamodb_cache.set.assert_not_called()

    def test_avp_client_uses_l4_when_flag_on(self):
        """The gate is a switch: with the flag on, L4 is read + written again."""
        import asyncio

        import avp_client

        from models import AVPDecision, Decision

        client = avp_client.AVPClient()
        client.policy_store_id = "ps-1"
        client.memory_cache = MagicMock()
        client.memory_cache.get.return_value = None
        client.dynamodb_cache = MagicMock()
        client.dynamodb_cache.get.return_value = None

        with (
            patch.object(avp_client, "ENABLE_L4_DECISION_CACHE", True),
            patch.object(
                client,
                "_call_avp",
                new=AsyncMock(
                    return_value=AVPDecision(decision=Decision.ALLOW, reasons=[], errors=[])
                ),
            ),
        ):
            asyncio.run(
                client.is_authorized(
                    principal=_user_principal(),
                    action="assets:read",
                    resource_type="assets",
                    resource_id="a-1",
                )
            )
        client.dynamodb_cache.get.assert_called_once()
        client.dynamodb_cache.set.assert_called_once()

    def test_decision_path_never_touches_l4(self, lambda_ctx):
        """An ALLOW decision reads/writes only L1 — never the DynamoDB L4 cache."""
        principal = _user_principal(permissions=["assets:read"])
        client = _authorizer_handler.AVP_CLIENT
        with (
            _patch_jwt_principal(principal),
            patch.object(client, "dynamodb_cache") as ddb,
            patch.object(
                _grants_resolver,
                "resolve_grants_context_field",
                return_value="[]",
            ),
        ):
            # AVP is off, so is_authorized isn't even called; but assert the L4
            # cache object is never touched across the whole decision path.
            _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)
            ddb.get.assert_not_called()
            ddb.set.assert_not_called()


class TestMemberRole:
    """The authorizer reads the member's role and forwards it (the role baseline)."""

    def test_user_role_feeds_grants_and_context(self, lambda_ctx):
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(_grants_resolver, "resolve_member_role", return_value="admin") as role,
            patch.object(
                _grants_resolver, "resolve_grants_context_field", return_value="[]"
            ) as mock_resolve,
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        role.assert_called_once_with("tenant-1", "user-1")
        assert mock_resolve.call_args.kwargs["role"] == "admin"
        assert response["context"]["memberRole"] == "admin"

    def test_no_role_forwards_empty(self, lambda_ctx):
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(_grants_resolver, "resolve_member_role", return_value=None),
            patch.object(_grants_resolver, "resolve_grants_context_field", return_value="[]"),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)
        assert response["context"]["memberRole"] == ""

    def test_deny_reads_no_role(self, lambda_ctx):
        principal = _user_principal(permissions=["assets:read"])
        with (
            _patch_jwt_principal(principal),
            patch.object(_grants_resolver, "resolve_member_role") as role,
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=_UNMAPPED_ARN), lambda_ctx)
        role.assert_not_called()


class TestMembershipHolder:
    def test_user_is_own_holder(self):
        assert _authorizer_handler._membership_holder(_user_principal()) == "user-1"

    def test_service_as_itself_has_none(self):
        svc = _user_principal(principalType=PrincipalType.SERVICE, principalId="svc")
        assert _authorizer_handler._membership_holder(svc) is None

    def test_explicit_on_behalf_of_has_none(self):
        svc = _user_principal(
            principalType=PrincipalType.SERVICE,
            principalId="svc",
            metadata={"on_behalf_of": {"user_id": "human-1"}},
        )
        assert _authorizer_handler._membership_holder(svc) is None

    def test_gateway_actor_is_the_human(self):
        svc = _user_principal(
            principalType=PrincipalType.SERVICE,
            principalId="agents-runtime",
            metadata={"on_behalf_of": {"user_id": "human-1"}, "gateway_actor": True},
        )
        assert _authorizer_handler._membership_holder(svc) == "human-1"
