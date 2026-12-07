"""Unit-level coverage for the resolver's supporting logic.

The behavioral suite (``test_resource_attribute_resolution.py``) drives the whole
handler and the fail-closed guardrail proves every failure mode denies. This
suite fills the remaining gaps around the small, sharp pieces those two do not
exercise directly:

  * ``avp_client._extract_resource_owner`` — the shape adapter that turns the
    resolver's ``resource_attributes["owner"]`` into an owner id (plain string,
    AVP entity-typed, blank, absent) — only name-checked by the AST guardrail.
  * ``cache.memory_cache._attribute_fingerprint`` / ``build_cache_key`` — the
    cache-key teeth (AC #3): the fingerprint must be shape-INDEPENDENT (typed vs
    plain yield the same key) and a tenant-only change must still vary the key.
  * ``resource_attributes`` L4 (DynamoDB) attribute cache — round-trip, TTL
    expiry, and best-effort failure-swallowing — untouched by the behavioral
    suite (which disables ``AUTH_TABLE_NAME`` to stay on the L1 path).

Bundle modules use bare imports and stub the ``cachetools``/``jwt`` leaf deps,
mirroring the fresh-import convention of the behavioral suite.
"""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

_LEAF_STUBS = ("jwt", "cachetools")
_FRESH = ("avp_client", "resource_attributes", "resilience", "models")
_FRESH += ("cache", "cache.memory_cache", "cache.dynamodb_cache")

_saved: dict[str, types.ModuleType | None] = {
    n: sys.modules.get(n) for n in (*_LEAF_STUBS, *_FRESH)
}
for _name in _LEAF_STUBS:
    if _saved[_name] is None:
        _stub = types.ModuleType(_name)
        _stub.__dict__.setdefault("__getattr__", lambda name: MagicMock())
        sys.modules[_name] = _stub

try:
    for _name in _FRESH:
        sys.modules.pop(_name, None)
    import resource_attributes as _ra  # noqa: E402
    from avp_client import _extract_resource_owner, _extract_resource_tenant  # noqa: E402
    from cache.memory_cache import _attribute_fingerprint, build_cache_key  # noqa: E402
finally:
    for _name, _orig in _saved.items():
        if _orig is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _orig


# ===========================================================================
# _extract_resource_owner — shape adapter (AC #1: arms OwnerFullAccessPolicyV2)
# ===========================================================================


class TestExtractResourceOwner:
    def test_plain_string_owner(self):
        assert _extract_resource_owner({"owner": "user-1"}) == "user-1"

    def test_entity_typed_owner(self):
        typed = {
            "owner": {"entityIdentifier": {"entityType": "MediaLake::User", "entityId": "u-9"}}
        }
        assert _extract_resource_owner(typed) == "u-9"

    def test_absent_owner_is_none(self):
        assert _extract_resource_owner({"tenant_id": "t-1"}) is None

    def test_none_attributes_is_none(self):
        assert _extract_resource_owner(None) is None

    def test_blank_owner_is_none(self):
        # A whitespace owner must never become a live owner (would fabricate a
        # resource.owner and risk a spurious OwnerFullAccessPolicyV2 permit).
        assert _extract_resource_owner({"owner": "   "}) is None

    def test_malformed_typed_owner_is_none(self):
        assert _extract_resource_owner({"owner": {"entityIdentifier": {}}}) is None


# ===========================================================================
# _extract_resource_tenant — sibling adapter (kept honest alongside owner)
# ===========================================================================


class TestExtractResourceTenant:
    def test_plain_and_typed_agree(self):
        assert _extract_resource_tenant({"tenant_id": "t-1"}) == "t-1"
        assert _extract_resource_tenant({"tenant_id": {"string": "t-1"}}) == "t-1"

    def test_blank_tenant_is_none(self):
        assert _extract_resource_tenant({"tenant_id": "  "}) is None


# ===========================================================================
# build_cache_key / _attribute_fingerprint — AC #3 cache-key correctness
# ===========================================================================

_BASE = {
    "tenant_id": "t-1",
    "principal_type": "user",
    "principal_id": "u-1",
    "action": "pipelines:read",
    "resource_type": "pipelines",
    "resource_id": "p-1",
}


class TestCacheKeyFingerprint:
    def test_no_attributes_is_backward_compatible_base_key(self):
        assert build_cache_key(**_BASE) == "auth:v2:t-1:user:u-1:pipelines:read:pipelines:p-1"

    def test_fingerprint_is_shape_independent(self):
        """Typed and plain resource_attributes MUST produce the SAME key, or a
        warm decision would miss the cache purely on encoding differences."""
        plain = build_cache_key(**_BASE, resource_attributes={"tenant_id": "t-1", "owner": "u-1"})
        typed = build_cache_key(
            **_BASE,
            resource_attributes={
                "tenant_id": {"string": "t-1"},
                "owner": {"entityIdentifier": {"entityType": "MediaLake::User", "entityId": "u-1"}},
            },
        )
        assert plain == typed
        assert ":attr:" in plain

    def test_changed_owner_changes_key(self):
        a = build_cache_key(**_BASE, resource_attributes={"tenant_id": "t-1", "owner": "u-1"})
        b = build_cache_key(**_BASE, resource_attributes={"tenant_id": "t-1", "owner": "u-2"})
        assert a != b

    def test_changed_resource_tenant_changes_key(self):
        """A different resolved resource tenant (cross-tenant instance) must not
        reuse an in-tenant decision's cached ALLOW."""
        a = build_cache_key(**_BASE, resource_attributes={"tenant_id": "t-1"})
        b = build_cache_key(**_BASE, resource_attributes={"tenant_id": "t-2"})
        assert a != b

    def test_empty_fingerprint_falls_back_to_base(self):
        # resource_attributes present but carrying nothing that varies a decision.
        key = build_cache_key(**_BASE, resource_attributes={"unrelated": "x"})
        assert key == build_cache_key(**_BASE)

    def test_fingerprint_helper_owner_only_and_tenant_only(self):
        assert _attribute_fingerprint({"owner": "u-1"}) == ":u-1"
        assert _attribute_fingerprint({"tenant_id": "t-1"}) == "t-1:"
        assert _attribute_fingerprint({}) == ""


# ===========================================================================
# L4 attribute cache (DynamoDB on the AUTH table) — round-trip / TTL / swallow
# ===========================================================================


class _FakeTable:
    """Minimal stand-in for a boto3 DynamoDB Table used by the L4 cache."""

    def __init__(self):
        self.store: dict[tuple, dict] = {}
        self.put_calls = 0

    def put_item(self, Item):  # noqa: N803 (boto3 kwarg casing)
        self.put_calls += 1
        self.store[(Item["PK"], Item["SK"])] = dict(Item)

    def get_item(self, Key, **kwargs):  # noqa: N803
        item = self.store.get((Key["PK"], Key["SK"]))
        return {"Item": item} if item is not None else {}


class _FakeResource:
    def __init__(self, table: _FakeTable):
        self._table = table

    def Table(self, name):  # noqa: N802 (boto3 method casing)
        return self._table


@pytest.fixture
def resolver_with_l4(monkeypatch):
    monkeypatch.setenv("AUTH_TABLE_NAME", "ml2-test-auth")
    r = _ra.ResourceAttributeResolver()
    table = _FakeTable()
    monkeypatch.setattr(r, "_resource", lambda: _FakeResource(table))
    return r, table


class TestL4AttributeCache:
    def test_set_then_get_round_trips_tenant_and_owner(self, resolver_with_l4):
        r, _ = resolver_with_l4
        key = "rattr:v1:TENANT#t-1:pipelines:p-1"
        r._l4_set(key, _ra._AttrCacheValue(tenant_id="t-1", owner="u-1"))
        got = r._l4_get(key)
        assert got is not None
        assert got.tenant_id == "t-1"
        assert got.owner == "u-1"

    def test_set_without_owner_round_trips_none_owner(self, resolver_with_l4):
        r, _ = resolver_with_l4
        key = "rattr:v1:TENANT#t-1:assets:a-1"
        r._l4_set(key, _ra._AttrCacheValue(tenant_id="t-1", owner=None))
        got = r._l4_get(key)
        assert got is not None
        assert got.tenant_id == "t-1"
        assert got.owner is None

    def test_expired_l4_entry_is_ignored(self, resolver_with_l4):
        r, table = resolver_with_l4
        key = "rattr:v1:TENANT#t-1:pipelines:p-1"
        r._l4_set(key, _ra._AttrCacheValue(tenant_id="t-1", owner="u-1"))
        # Force the stored TTL into the past.
        table.store[(f"RATTR#{key}", "ATTRIBUTES")]["ttl"] = int(time.time()) - 1
        assert r._l4_get(key) is None

    def test_miss_returns_none(self, resolver_with_l4):
        r, _ = resolver_with_l4
        assert r._l4_get("rattr:v1:TENANT#t-1:pipelines:absent") is None

    def test_l4_disabled_without_auth_table(self, monkeypatch):
        monkeypatch.delenv("AUTH_TABLE_NAME", raising=False)
        r = _ra.ResourceAttributeResolver()
        # No table configured → both ops are no-ops (never touch boto3).
        r._l4_set("k", _ra._AttrCacheValue(tenant_id="t", owner=None))
        assert r._l4_get("k") is None

    def test_l4_read_failure_is_swallowed(self, resolver_with_l4):
        """L4 is best-effort: a read error must NOT change the decision outcome —
        it returns None so the resolver falls through to a fresh fetch."""
        r, _ = resolver_with_l4

        class _Boom:
            def Table(self, name):  # noqa: N802
                raise RuntimeError("dynamo down")

        r._resource = lambda: _Boom()
        assert r._l4_get("rattr:v1:TENANT#t-1:pipelines:p-1") is None

    def test_l4_write_failure_is_swallowed(self, resolver_with_l4):
        r, _ = resolver_with_l4

        class _Boom:
            def Table(self, name):  # noqa: N802
                raise RuntimeError("dynamo down")

        r._resource = lambda: _Boom()
        # Must not raise (the fetch already succeeded; caching is best-effort).
        r._l4_set(
            "rattr:v1:TENANT#t-1:pipelines:p-1", _ra._AttrCacheValue(tenant_id="t", owner=None)
        )


class TestAuthorityScope:
    """The derived tenant-scoped vs owned classification.

    ``authority_scope`` is derived from the resolved ``owner``, not stored: a
    RESOLVED resource with no owner is tenant-scoped (``"tenant"`` — shared
    tenant-wide, e.g. a connector-ingested asset); one with a real owner is
    ``"owned"`` (attribute-based sharing). Every resource is tenant-rooted
    regardless; this only classifies ownership within the tenant boundary.
    """

    def test_resolved_without_owner_is_tenant_scoped(self):
        outcome = _ra.ResourceAttributeOutcome(
            status=_ra.FetchStatus.RESOLVED, tenant_id="t-1", owner=None
        )
        assert outcome.authority_scope == "tenant"

    def test_resolved_with_owner_is_owned(self):
        outcome = _ra.ResourceAttributeOutcome(
            status=_ra.FetchStatus.RESOLVED, tenant_id="t-1", owner="u-1"
        )
        assert outcome.authority_scope == "owned"

    def test_no_fetch_has_no_authority_scope(self):
        # Unmodelled / list-create resources are proceed-to-AVP, not classified.
        outcome = _ra.ResourceAttributeOutcome(status=_ra.FetchStatus.NO_FETCH)
        assert outcome.authority_scope is None

    def test_deny_outcomes_have_no_authority_scope(self):
        # A fail-closed DENY short-circuits before any scope classification.
        for status in (
            _ra.FetchStatus.DENY_TIMEOUT,
            _ra.FetchStatus.DENY_NOT_FOUND,
            _ra.FetchStatus.DENY_FETCH_ERROR,
        ):
            outcome = _ra.ResourceAttributeOutcome(status=status, reason="x")
            assert outcome.authority_scope is None

    def test_connector_ingested_asset_is_tenant_scoped(self):
        # An asset core row carries no owner column, so a
        # resolved asset is tenant-scoped (un-owned) by construction.
        outcome = _ra.ResourceAttributeOutcome(
            status=_ra.FetchStatus.RESOLVED, tenant_id="t-1", owner=None
        )
        assert outcome.authority_scope == "tenant"
        assert outcome.is_resolved is True
        assert outcome.is_deny is False


class TestAssetCollectionLiterals:
    """Literal sub-paths under /assets are collections, NOT asset ids (test deployment regression).

    Without these literals the resolver fetched e.g. ``ASSET#duplicate-review``, missed the
    row, and fail-closed DENY'd valid routes: the Duplicate Review surface, by-location
    (backs the Worker's storage-state PATCH resolution + the Explorer registration column),
    by-checksum, and resolve.
    """

    @pytest.mark.parametrize(
        "literal",
        [
            "duplicate-review",
            "by-location",
            "by-checksum",
            "resolve",
            "provenance-declarations",
            "bulk",
        ],
    )
    def test_asset_literal_subpaths_no_fetch(self, literal):
        resolver = _ra.ResourceAttributeResolver()
        outcome = resolver.resolve("assets", literal, "tenant-1")
        assert outcome.status is _ra.FetchStatus.NO_FETCH

    def test_asset_literal_with_trailing_segments_no_fetch(self):
        # GET /assets/duplicate-review/{candidateId} → resource_id "duplicate-review/drc-1"
        resolver = _ra.ResourceAttributeResolver()
        outcome = resolver.resolve("assets", "duplicate-review/drc-1", "tenant-1")
        assert outcome.status is _ra.FetchStatus.NO_FETCH

    def test_concrete_asset_id_still_fetches(self, monkeypatch):
        # A real asset id must NOT be treated as a literal — the fetch path still runs
        # (unconfigured table env here → the fail-closed DENY_FETCH_ERROR branch).
        monkeypatch.delenv("ASSETS_TABLE_NAME", raising=False)
        resolver = _ra.ResourceAttributeResolver()
        outcome = resolver.resolve("assets", "a1b2c3", "tenant-1")
        assert outcome.status is _ra.FetchStatus.DENY_FETCH_ERROR


def test_bulk_trash_path_is_not_fetched_as_an_asset_id():
    """POST /assets/bulk/trash → resource_id "bulk/trash". Fetching ``ASSET#bulk`` would
    miss and fail-closed DENY every bulk trash."""
    resolver = _ra.ResourceAttributeResolver()
    assert resolver.resolve("assets", "bulk/trash", "tenant-1").status is _ra.FetchStatus.NO_FETCH
