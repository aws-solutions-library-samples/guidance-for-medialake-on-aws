"""Resource Attributes at Decision Time, through the REAL handler.

These tests cover the decision-time resource-attribute fetch that the earlier
authorizer changes deferred: resolve a resource's REAL ``owner`` + true ``tenant_id``
(a DynamoDB point read), bounded by a botocore timeout and executed through a
bundle-vendored circuit breaker, feed them into ``_call_avp``, fail CLOSED on
every fetch failure, and cache the result.

These tests drive the real ``handler.handler`` (only the DynamoDB fetch and the
AVP boundary are mocked) and assert the emitted policy ``Effect`` — the DENY/ALLOW
OUTCOME, never mere absence-of-exception (a lesson from earlier retrospectives). They
cover:

  * AC #1/#2 timeout   → DENY, and AVP is never called (fail before the round-trip)
  * AC #2   breaker OPEN → DENY (after ``failure_threshold`` fetch failures)
  * AC #2   not-found   → DENY (unresolvable required attribute)
  * AC #2   fetch error → DENY, and the failed-fetch DENY is NOT cached
  * AC #1   owner match → ALLOW (the resolved owner enables OwnerFullAccessPolicyV2,
            impossible before this story)
  * AC #2   no-fetch cases (list ``*`` / ``/me``) are NOT denied (regression: the
            fetch must not turn legitimate non-instance traffic into DENY)
  * AC #3   cache: a warm identical request does NOT re-fetch; a changed resolved
            owner yields a DIFFERENT decision cache key (no stale ALLOW)

Follows the stub-then-fresh-import convention of
``test_authorizer_fail_closed_defaults.py``. ``Principal`` is
``populate_by_name=True`` (tenant aliased ``tenantId``) — seed via ``tenantId=``.
The resource tables the resolver reads are wired via env BEFORE the bundle import
so ``resource_attributes`` picks them up; the module-scope circuit breaker is
reset per test so a tripped breaker from one test cannot leak into the next.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
# Wire the resource tables BEFORE importing the bundle so the resolver's fetch
# specs resolve a table name (a missing env var is itself a fail-closed DENY,
# which we test explicitly via monkeypatch below rather than by omission here).
os.environ.setdefault("ASSETS_TABLE_NAME", "ml2-test-assets")
os.environ.setdefault("PIPELINES_TABLE_NAME", "ml2-test-pipelines")
# No AUTH_TABLE_NAME → the resolver's L4 attribute cache is disabled, so tests
# exercise the fetch + L1 path deterministically without a DynamoDB round-trip.

_LEAF_STUBS = ("jwt", "cachetools")
_FRESH = [
    "handler",
    "audit_emitter",
    "avp_client",
    "resource_attributes",
    "resilience",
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

# GET /assets/a-1 → route perm "assets:read"; a concrete resource → resolver fetches.
_ASSETS_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/assets/a-1"
# GET /pipelines/p-1 → concrete pipeline resource (owner + tenant resolvable).
_PIPELINES_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/pipelines/p-1"
# Pipeline SUB-RESOURCE routes: _parse_method_arn returns the multi-segment tail
# as resource_id (e.g. "p-1/execute"), but the row to authorize is still the
# instance p-1. The resolver MUST reduce to the first segment, else these fetch a
# non-existent PIPELINE#p-1/execute row and spuriously DENY (AC #2 over-DENY).
_PIPELINE_EXECUTE_ARN = (
    "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/POST/pipelines/p-1/execute"
)
_PIPELINE_EXECUTIONS_ARN = (
    "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/pipelines/p-1/executions"
)
_PIPELINE_DRAFT_TEST_ARN = (
    "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/POST/pipelines/p-1/drafts/d-9/test"
)
# GET /assets → resource_id == "*" (list route) → NO fetch.
_ASSETS_LIST_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/collections"
# GET /me → remapped to UserProfile → NO fetch.
_ME_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/me"


def _user_principal(**overrides) -> Principal:
    kwargs = {
        "principalType": PrincipalType.USER,
        "principalId": "user-1",
        "tenantId": "tenant-1",
        "groups": [],
        "teams": ["TeamAlpha"],
        "permissions": ["assets:read", "pipelines:read"],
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
def avp_on(monkeypatch):
    """The resolver only runs on the AVP-on (resource-ABAC) path."""
    monkeypatch.setattr(_authorizer_handler, "ENABLE_AVP_AUTHORIZATION", True)


@pytest.fixture(autouse=True)
def _fresh_resolver_state():
    """Reset the module-scope breaker + L1 cache so each test is isolated.

    The circuit breaker and the attribute L1 cache are module singletons that
    persist across warm invocations (by design). Reset them per test so a tripped
    breaker or a cached attribute from one test cannot leak into the next.
    """
    resolver = _authorizer_handler.RESOLVER
    resolver.breaker.reset()
    resolver._l1.clear()
    yield
    resolver.breaker.reset()
    resolver._l1.clear()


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


def _patch_fetch(side_effect=None, return_value=None):
    """Patch the resolver's raw DynamoDB point-read (the only fetch boundary).

    ``_get_item(table_name, key)`` is the single method that touches boto3; the
    breaker + timeout wrap it. Patching it lets tests drive every fetch outcome
    (row / no row / timeout / error) without a real table.
    """
    resolver = _authorizer_handler.RESOLVER
    mock = MagicMock(side_effect=side_effect, return_value=return_value)
    return patch.object(resolver, "_get_item", mock), mock


# ===========================================================================
# AC #1 / #2 — a fetch that times out denies, and AVP is never consulted
# ===========================================================================


class TestTimeoutDenies:
    def test_timeout_yields_deny_and_skips_avp(self, lambda_ctx):
        principal = _user_principal()
        fetch_patch, fetch_mock = _patch_fetch(
            side_effect=ReadTimeoutError(endpoint_url="dynamodb")
        )
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert fetch_mock.called  # the fetch was attempted
        assert not avp_mock.called  # ...and denied BEFORE any AVP round-trip


# ===========================================================================
# AC #2 — a tripped circuit breaker denies without attempting the fetch
# ===========================================================================


class TestBreakerOpenDenies:
    def test_breaker_open_after_threshold_denies_without_fetch(self, lambda_ctx):
        principal = _user_principal()
        # Trip the breaker: failure_threshold (5) consecutive fetch failures.
        threshold = _authorizer_handler.RESOLVER.breaker.config.failure_threshold
        fetch_patch, fetch_mock = _patch_fetch(
            side_effect=ReadTimeoutError(endpoint_url="dynamodb")
        )
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            for i in range(threshold):
                resp = _authorizer_handler.handler(
                    _jwt_event(
                        method_arn=f"arn:aws:execute-api:us-east-1:1:a/prod/GET/assets/a-{i}"
                    ),
                    lambda_ctx,
                )
                assert _effects(resp) == ["Deny"]

            fetch_calls_after_trip = fetch_mock.call_count
            # Next request: breaker is OPEN → deny WITHOUT attempting the fetch.
            resp = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(resp) == ["Deny"]
        assert fetch_mock.call_count == fetch_calls_after_trip  # no new fetch attempt
        assert not avp_mock.called


# ===========================================================================
# AC #2 — a resource row that is not found denies (unresolvable required attr)
# ===========================================================================


class TestNotFoundDenies:
    def test_missing_row_yields_deny(self, lambda_ctx):
        principal = _user_principal()
        fetch_patch, _ = _patch_fetch(return_value=None)  # get_item → no Item
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not avp_mock.called


# ===========================================================================
# AC #2 — a fetch ClientError denies, and the failed-fetch DENY is NOT cached
# ===========================================================================


class TestFetchErrorDeniesAndDoesNotCache:
    def test_client_error_denies_and_refetches_next_time(self, lambda_ctx):
        principal = _user_principal()
        err = ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem")
        fetch_patch, fetch_mock = _patch_fetch(side_effect=err)
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            r1 = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)
            r2 = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(r1) == ["Deny"]
        assert _effects(r2) == ["Deny"]
        assert not avp_mock.called
        # The failed fetch was NOT cached: the second identical request re-fetched
        # (a transient error can never poison the attribute cache into a stale DENY).
        assert fetch_mock.call_count == 2

    def test_missing_table_env_denies(self, lambda_ctx, monkeypatch):
        """A modelled resource type whose table env var is unset is a config gap
        on a resource-scoped ABAC decision → fail closed (never proceed with an
        unresolved required attribute)."""
        principal = _user_principal()
        monkeypatch.delenv("ASSETS_TABLE_NAME", raising=False)
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Deny"]
        assert not avp_mock.called


# ===========================================================================
# AC #1 — a resolved owner match reaches ALLOW (the permit impossible pre-2.7)
# ===========================================================================


class TestOwnerMatchAllows:
    def test_resolved_pipeline_owner_enables_allow(self, lambda_ctx):
        """A pipeline whose resolved ``owner_id == principal`` → the resolver
        supplies ``owner`` → AVP (OwnerFullAccessPolicyV2) ALLOWs → Allow policy.

        Proves the fetch actually ENABLES the owner permit that was structurally
        impossible before this story (owner was always omitted)."""
        principal = _user_principal()
        # Pipeline row: real owner is this principal, tenant is the caller's tenant.
        fetch_patch, _ = _patch_fetch(
            return_value={"tenant_id": "tenant-1", "owner_id": "user-1", "name": "p"}
        )
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["OwnerFullAccess permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_PIPELINES_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        # The resolver fed the real owner + true tenant into AVP.
        assert avp_mock.called
        passed_attrs = avp_mock.call_args.kwargs["resource_attributes"]
        assert passed_attrs["tenant_id"] == "tenant-1"
        assert passed_attrs["owner"] == "user-1"

    def test_resolved_asset_passes_tenant_without_owner(self, lambda_ctx):
        """An asset row has no ``owner`` column, so the resolver passes the true
        tenant and OMITS owner (OwnerFullAccessPolicyV2 stays dormant) — access is
        via TenantMemberGeneralAccessPolicy. Proves we never fabricate an owner."""
        principal = _user_principal()
        fetch_patch, _ = _patch_fetch(return_value={"tenant_id": "tenant-1", "title": "an asset"})
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["TenantMember permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ASSETS_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        passed_attrs = avp_mock.call_args.kwargs["resource_attributes"]
        assert passed_attrs["tenant_id"] == "tenant-1"
        assert "owner" not in passed_attrs  # asset row carries no owner


# ===========================================================================
# AC #2 (regression) — no-fetch cases are NOT denied and do NOT fetch
# ===========================================================================


class TestNoFetchCasesNotDenied:
    def test_list_route_star_is_not_denied_and_does_not_fetch(self, lambda_ctx):
        """GET /collections (resource_id == "*") is a list route — no concrete resource
        to fetch. It must reach AVP as before (NOT be turned into a DENY)."""
        # The list route requires the "collections:list" capability at the edge.
        principal = _user_principal(
            permissions=["collections:read", "collections:list", "pipelines:read"]
        )
        fetch_patch, fetch_mock = _patch_fetch(return_value={"tenant_id": "tenant-1"})
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["TenantMember permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_ASSETS_LIST_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        assert not fetch_mock.called  # nothing to fetch
        # No resource_attributes are supplied for a list route.
        assert avp_mock.call_args.kwargs.get("resource_attributes") is None

    @pytest.mark.parametrize(
        ("arn", "perms"),
        [
            (_PIPELINE_EXECUTE_ARN, ["pipelines:execute", "pipelines:read"]),
            (_PIPELINE_EXECUTIONS_ARN, ["pipelines.executions:list", "pipelines:read"]),
            (_PIPELINE_DRAFT_TEST_ARN, ["pipelines:execute", "pipelines:read"]),
        ],
    )
    def test_pipeline_subresource_routes_resolve_instance_not_deny(self, lambda_ctx, arn, perms):
        """A pipeline SUB-RESOURCE route (execute / executions / draft test) carries
        a multi-segment resource_id ("p-1/execute"); the resolver must reduce to the
        instance ("p-1") and fetch the REAL row — not point-read a non-existent
        "PIPELINE#p-1/execute" and spuriously DENY (AC #2 over-DENY regression)."""
        principal = _user_principal(permissions=perms)

        # Only the instance row (SK=PIPELINE#p-1) exists — the raw tail would miss.
        def _fetch(table_name, key):  # noqa: ANN001, ARG001
            return (
                {"tenant_id": "tenant-1", "owner_id": "user-1"}
                if key["SK"] == "PIPELINE#p-1"
                else None
            )

        resolver = _authorizer_handler.RESOLVER
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            patch.object(resolver, "_get_item", MagicMock(side_effect=_fetch)),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=arn), lambda_ctx)

        assert _effects(response) == ["Allow"]
        assert avp_mock.called  # reached AVP with the real row's attributes
        passed_attrs = avp_mock.call_args.kwargs["resource_attributes"]
        assert passed_attrs["tenant_id"] == "tenant-1"
        assert passed_attrs["owner"] == "user-1"

    def test_me_route_is_not_denied_and_does_not_fetch(self, lambda_ctx):
        """GET /me → UserProfile (user_id == principal already known) — no fetch."""
        principal = _user_principal(permissions=[])
        fetch_patch, fetch_mock = _patch_fetch(return_value={"tenant_id": "tenant-1"})
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["SelfAccess permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(_jwt_event(method_arn=_ME_ARN), lambda_ctx)

        assert _effects(response) == ["Allow"]
        assert not fetch_mock.called
        assert avp_mock.call_args.kwargs["resource_type"] == "UserProfile"


# ===========================================================================
# AC #3 — cache: warm request does not re-fetch; changed owner ⇒ different key
# ===========================================================================


class TestAttributeAndDecisionCaching:
    def test_warm_request_does_not_refetch(self, lambda_ctx):
        """A second identical resource-scoped request is served from the resolver's
        L1 attribute cache — the fetch runs ONCE (AC #3 hot path)."""
        principal = _user_principal()
        fetch_patch, fetch_mock = _patch_fetch(
            return_value={"tenant_id": "tenant-1", "owner_id": "user-1"}
        )
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            _authorizer_handler.handler(_jwt_event(method_arn=_PIPELINES_ARN), lambda_ctx)
            _authorizer_handler.handler(_jwt_event(method_arn=_PIPELINES_ARN), lambda_ctx)

        assert fetch_mock.call_count == 1  # warm decision did not re-fetch

    def test_changed_owner_yields_different_decision_cache_key(self, lambda_ctx):
        """AC #3 teeth: a changed resolved ``owner`` MUST produce a different AVP
        decision cache key, so an ownership change cannot serve a stale ALLOW."""
        from cache.memory_cache import build_cache_key

        base_args = {
            "tenant_id": "tenant-1",
            "principal_type": "user",
            "principal_id": "user-1",
            "action": "pipelines:read",
            "resource_type": "pipelines",
            "resource_id": "p-1",
        }
        key_owner_a = build_cache_key(
            **base_args, resource_attributes={"tenant_id": "tenant-1", "owner": "user-1"}
        )
        key_owner_b = build_cache_key(
            **base_args, resource_attributes={"tenant_id": "tenant-1", "owner": "user-2"}
        )
        key_no_attr = build_cache_key(**base_args)

        assert key_owner_a != key_owner_b  # changed owner ⇒ new key (no stale ALLOW)
        # Backward-compatible: the base key is unchanged when no attributes vary it.
        assert key_no_attr.endswith("pipelines:read:pipelines:p-1")
        assert ":attr:" in key_owner_a


# ===========================================================================
# Collections — the level comes from Auth's projection, not the Collections table
# ===========================================================================

_COLLECTION_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123/prod/GET/collections/c-1"


class TestCollectionRoutesUseTheProjection:
    def _outcome(self, **kw):
        from resource_attributes import FetchStatus, ResourceAttributeOutcome

        return ResourceAttributeOutcome(status=FetchStatus.RESOLVED, tenant_id="tenant-1", **kw)

    def test_the_level_and_fingerprint_reach_avp_and_nothing_else(self, lambda_ctx):
        principal = _user_principal(permissions=["collections:read"])
        outcome = self._outcome(access_level="editor", access_fingerprint="0123456789abcdef")
        allow = AVPDecision(decision=Decision.ALLOW, reasons=["permit"], errors=[])
        avp_mock = AsyncMock(return_value=allow)
        fetch_patch, fetch_mock = _patch_fetch(return_value={"tenant_id": "tenant-1"})
        with (
            _patch_jwt_principal(principal),
            fetch_patch,
            patch.object(
                _authorizer_handler, "resolve_collection_access", return_value=outcome
            ) as resolve,
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_COLLECTION_ARN), lambda_ctx
            )

        assert _effects(response) == ["Allow"]
        assert resolve.call_args.args[1] == "c-1"
        assert not fetch_mock.called  # the generic resolver (and so its table) is not used
        assert avp_mock.call_args.kwargs["resource_attributes"] == {
            "tenant_id": "tenant-1",
            "access_level": "editor",
            "access_fingerprint": "0123456789abcdef",
        }

    @pytest.mark.parametrize(
        "status_name",
        ["DENY_NOT_FOUND", "DENY_TIMEOUT", "DENY_BREAKER_OPEN", "DENY_FETCH_ERROR"],
    )
    def test_a_failed_read_denies_before_avp(self, lambda_ctx, status_name):
        from resource_attributes import FetchStatus, ResourceAttributeOutcome

        principal = _user_principal(permissions=["collections:read"])
        outcome = ResourceAttributeOutcome(status=FetchStatus[status_name], reason="x")
        avp_mock = AsyncMock()
        with (
            _patch_jwt_principal(principal),
            patch.object(_authorizer_handler, "resolve_collection_access", return_value=outcome),
            patch.object(_authorizer_handler.AVP_CLIENT, "is_authorized", new=avp_mock),
        ):
            response = _authorizer_handler.handler(
                _jwt_event(method_arn=_COLLECTION_ARN), lambda_ctx
            )

        assert _effects(response) == ["Deny"]
        assert not avp_mock.called
