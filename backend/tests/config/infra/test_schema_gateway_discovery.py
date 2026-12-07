"""Asset-schema DISCOVERY for the bindable-field catalog (domain-adjacent, mocked HTTP).

The catalog previously resolved a hardcoded tuple of the five seeded asset
schemas, so a TENANT-AUTHORED asset schema's fields never reached the Search
Profile picker — the same class of gap the catalog exists to close, one level up.

What these tests pin:

* tenant-authored schemas are discovered and their fields offered;
* pagination is FOLLOWED, so a large catalog is never silently truncated;
* a listing failure degrades to the seeded set rather than blanking the picker;
* the resolve order stays deterministic, because ``declared_fields`` dedupes by
  ``fieldId`` on a first-wins basis — an order-dependent winner would make a
  composed field's display name and ceiling vary between calls;
* segment-grain schemas never leak in: their fields live in ``segment``,
  not the asset projection.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# Path setup — import config's `infra` package WITHOUT leaking the surgery.
# ---------------------------------------------------------------------------
_CONFIG_SRC = str(Path(__file__).resolve().parents[3] / "src" / "config")

#: Sibling services each ship a top-level `infra` package, so only one can own the
#: name at a time and whichever was imported first wins. Config's copy has to be put
#: in front for the import below.
_SHADOWING_SRC_DIRS = ("/src/indexes", "/src/tenants", "/src/assets")


def _import_config_schema_gateway():
    """Import config's ``infra.schema_gateway``, leaving global state as it was.

    The path and module surgery is unavoidable — several services expose a top-level
    ``infra`` package — but it MUST NOT outlive the import. Previously it ran at module
    scope and was never undone, which changed the interpreter for the whole pytest
    session: ``/src/assets``, ``/src/indexes`` and ``/src/tenants`` stayed off
    ``sys.path``, and every already-imported ``infra*`` module stayed deleted from
    ``sys.modules``. Any test module imported afterwards (``tests/assets/infra/``,
    ``tests/schema/infra/``) then failed depending on COLLECTION ORDER — green when run
    alone, red in the full suite, and reporting the failure in an unrelated file. The
    ``del`` also left any module that already held a reference pointing at a stale copy.

    Keeping the returned module object by reference is sufficient: ``schema_gateway``
    resolves all of its imports at import time, so it keeps working after
    ``sys.modules`` is restored.

    The old predicate was ``startswith(("infra.", "infra"))``, which is both redundant
    (``"infra"`` already covers ``"infra."``) and too broad — it matched unrelated names
    such as ``infrastructure_utils``.
    """
    saved_path = list(sys.path)
    saved_modules = {
        name: module
        for name, module in sys.modules.items()
        if name == "infra" or name.startswith("infra.")
    }
    sys.path = [p for p in sys.path if not p.endswith(_SHADOWING_SRC_DIRS)]
    sys.path.insert(0, _CONFIG_SRC)
    for name in saved_modules:
        del sys.modules[name]
    try:
        return importlib.import_module("infra.schema_gateway")
    finally:
        for name in [n for n in sys.modules if n == "infra" or n.startswith("infra.")]:
            del sys.modules[name]
        sys.modules.update(saved_modules)
        sys.path = saved_path


schema_gateway = _import_config_schema_gateway()

#: The seeded asset blocks as ``namespace -> blockId``. V1 listed ``sch-system-asset-*`` ids;
#: a V2 block's identity is its NAMESPACE and its id is a minted uuid4, so the gateway's
#: ordering contract is expressed in namespaces and the ids here are opaque stand-ins.
SEEDED_BLOCKS: dict[str, str] = {
    "descriptive.base": "blk-seed-base",
    "technical.general": "blk-seed-general",
    "technical.video": "blk-seed-video",
    "technical.image": "blk-seed-image",
    "technical.audio": "blk-seed-audio",
}
SEEDED = tuple(SEEDED_BLOCKS.values())

#: What the gateway falls back to when discovery fails: the seeded NAMESPACES, each resolved to
#: its block through ``GET /schemas/blocks/by-namespace/{ns}``. No block id is mirrored in the config service.
FALLBACK_NAMESPACES = schema_gateway._SEEDED_ASSET_NAMESPACES


def _block(block_id: str) -> _Resp:
    return _Resp(200, {"data": {"blockId": block_id}})


class _Resp:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self.text = json.dumps(payload or {})


def _listing(ids: list[str], next_cursor: str | None = None) -> _Resp:
    """A block listing page.

    Each item carries ``blockId`` AND ``namespace``: the id addresses the artifact route, the
    namespace is what the gateway's resolve-order contract is written against.
    """
    by_id = {block_id: namespace for namespace, block_id in SEEDED_BLOCKS.items()}
    return _Resp(
        200,
        {
            "data": {
                "items": [{"blockId": i, "namespace": by_id.get(i, f"tenant.{i}")} for i in ids],
                "pagination": {"nextCursor": next_cursor, "hasMore": bool(next_cursor)},
            }
        },
    )


def _compiled(field_id: str, name: str, display: str = "") -> _Resp:
    return _Resp(
        200,
        {
            "data": {
                "compiledSchema": {
                    "x-medialake-capabilities": {
                        name: {
                            "fieldId": field_id,
                            "displayName": display or name,
                            "fieldType": "string",
                            "keywordEligible": "standard",
                            "facetEligible": True,
                        }
                    }
                }
            }
        },
    )


@pytest.fixture(autouse=True)
def _clear_caches(monkeypatch):
    # Endpoint resolution moved to shared_utilities.service_urls (one shared
    # PLATFORM_API_BASE_URL instead of fifteen per-service variables); its
    # resolver caches, so reset it around every test.
    from shared_utilities import service_urls

    monkeypatch.setenv(service_urls.BASE_URL_ENV, "https://schema.test")
    service_urls.reset_cache()
    schema_gateway._cache.clear()
    schema_gateway._ids_cache.clear()
    yield
    service_urls.reset_cache()
    schema_gateway._cache.clear()
    schema_gateway._ids_cache.clear()


def _route(responses: dict[str, _Resp], calls: list[str]):
    """Dispatch on URL so a test can answer listing and artifact reads differently."""

    def _fake(method, url, **kwargs):
        calls.append(url)
        for fragment, response in responses.items():
            if fragment in url:
                return response
        return _Resp(404)

    return _fake


class TestTenantAuthoredSchemasAreDiscovered:
    def test_a_tenant_authored_schema_reaches_the_catalog(self):
        calls: list[str] = []
        responses = {
            "blocks?scope=asset": _listing([*SEEDED, "blk-tenant-custom"]),
            "blk-seed-base/versions/1/artifact": _compiled("fld-base-title", "title"),
            "blk-tenant-custom/versions/1/artifact": _compiled("fld-custom-rights", "rightsHolder"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            fields, available = schema_gateway.declared_fields("tenant-1")

        assert available is True
        ids = {f["fieldId"] for f in fields}
        assert "fld-custom-rights" in ids, "tenant-authored field missing from the catalog"
        assert "fld-base-title" in ids

    def test_listing_is_paginated_not_truncated(self):
        """A tenant past one page must not silently lose its later schemas."""
        calls: list[str] = []

        def _fake(method, url, **kwargs):
            calls.append(url)
            if "blocks?scope=asset" in url and "cursor=" not in url:
                return _listing(list(SEEDED), next_cursor="CUR2")
            if "cursor=CUR2" in url:
                return _listing(["blk-tenant-page2"])
            if "blk-tenant-page2/versions/1/artifact" in url:
                return _compiled("fld-page2", "onPageTwo")
            if "artifact" in url:
                return _compiled("fld-base-title", "title")
            return _Resp(404)

        with patch.object(schema_gateway, "signed_request", _fake):
            fields, _ = schema_gateway.declared_fields("tenant-1")

        assert "fld-page2" in {f["fieldId"] for f in fields}
        assert any("cursor=CUR2" in c for c in calls), "second page was never requested"

    def test_only_asset_schemas_are_listed_so_segment_fields_cannot_leak(self):
        calls: list[str] = []
        responses = {
            "blocks?scope=asset": _listing(list(SEEDED)),
            "artifact": _compiled("fld-base-title", "title"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            schema_gateway.declared_fields("tenant-1")

        listings = [c for c in calls if "/artifact" not in c]
        assert listings, "expected at least one listing call"
        for call in listings:
            assert "scope=asset&plane=asset" in call
            assert "segment-schemas" not in call


class TestDegradation:
    def test_a_failed_listing_falls_back_to_the_seeded_set(self):
        """Blanking the picker would be worse than an incomplete picker."""
        calls: list[str] = []

        def _fake(method, url, **kwargs):
            calls.append(url)
            if "/by-namespace/" in url:
                namespace = url.rsplit("/", 1)[-1]
                return _block(f"blk-resolved-{namespace}")
            if "/artifact" not in url:
                raise RuntimeError("listing unreachable")
            return _compiled("fld-base-title", "title")

        with patch.object(schema_gateway, "signed_request", _fake):
            fields, available = schema_gateway.declared_fields("tenant-1")

        assert available is True
        assert "fld-base-title" in {f["fieldId"] for f in fields}
        for namespace in FALLBACK_NAMESPACES:
            assert any(c.endswith(f"/blocks/by-namespace/{namespace}") for c in calls), namespace
            assert any(f"blk-resolved-{namespace}/versions/1/artifact" in c for c in calls), (
                f"{namespace} not resolved on fallback"
            )

    def test_the_fallback_mirrors_no_block_id(self):
        """The ids are minted in the schema catalog; config must not hardcode them."""
        assert not hasattr(schema_gateway, "_SEEDED_ASSET_BLOCK_IDS")
        source = Path(schema_gateway.__file__).read_text(encoding="utf-8")
        assert "blk-" not in source

    def test_a_seeded_namespace_that_does_not_resolve_is_skipped(self):
        calls: list[str] = []

        def _fake(method, url, **kwargs):
            calls.append(url)
            if url.endswith("/by-namespace/descriptive.base"):
                return _block("blk-base")
            if "/by-namespace/" in url:
                return _Resp(404)
            if "/artifact" in url:
                return _compiled("fld-base-title", "title")
            return _Resp(500)

        with patch.object(schema_gateway, "signed_request", _fake):
            fields, available = schema_gateway.declared_fields("tenant-1")

        assert available is True
        assert [c for c in calls if "/artifact" in c] == [
            "https://schema.test/schemas/blocks/blk-base/versions/1/artifact"
        ]

    def test_a_non_200_listing_falls_back_to_the_seeded_set(self):
        calls: list[str] = []
        responses = {
            "blocks?scope=asset": _Resp(500),
            "by-namespace/descriptive.base": _block("blk-base"),
            "artifact": _compiled("fld-base-title", "title"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            fields, available = schema_gateway.declared_fields("tenant-1")

        assert available is True
        assert {f["fieldId"] for f in fields} == {"fld-base-title"}

    def test_everything_unavailable_still_reports_schema_unavailable(self):
        with patch.object(schema_gateway, "signed_request", lambda *a, **k: _Resp(503)):
            fields, available = schema_gateway.declared_fields("tenant-1")
        assert fields == []
        assert available is False


class TestDeterminism:
    def test_seeded_schemas_resolve_before_tenant_ones(self):
        """``declared_fields`` dedupes by fieldId first-wins, so resolve order
        decides which schema's displayName and ceiling survive for a composed
        field. Listing order comes from a DynamoDB index and must not decide it."""
        calls: list[str] = []
        # Listing deliberately returns the tenant schema FIRST.
        responses = {
            "blocks?scope=asset": _listing(["blk-tenant-custom", *SEEDED]),
            "artifact": _compiled("fld-x", "x"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            schema_gateway.declared_fields("tenant-1")

        resolves = [c for c in calls if "/artifact" in c]
        order = [next(s for s in [*SEEDED, "blk-tenant-custom"] if s in c) for c in resolves]
        assert order[0] == SEEDED_BLOCKS["descriptive.base"]
        assert order.index("blk-tenant-custom") == len(order) - 1

    def test_an_archived_seeded_schema_is_not_offered(self):
        """A listing that omits a seeded schema (archived) must not have its
        fields resurrected by the fallback tuple."""
        calls: list[str] = []
        responses = {
            "blocks?scope=asset": _listing([SEEDED_BLOCKS["descriptive.base"]]),
            "artifact": _compiled("fld-base-title", "title"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            schema_gateway.declared_fields("tenant-1")

        resolves = [c for c in calls if "/artifact" in c]
        assert len(resolves) == 1
        assert SEEDED_BLOCKS["descriptive.base"] in resolves[0]

    def test_discovered_ids_are_cached_so_the_catalog_is_not_re_listed(self):
        calls: list[str] = []
        responses = {
            "blocks?scope=asset": _listing(list(SEEDED)),
            "artifact": _compiled("fld-base-title", "title"),
        }
        with patch.object(schema_gateway, "signed_request", _route(responses, calls)):
            schema_gateway.declared_fields("tenant-1")
            first = len([c for c in calls if "/artifact" not in c])
            schema_gateway.declared_fields("tenant-1")
            second = len([c for c in calls if "/artifact" not in c])

        assert first == second, "the schema list was re-fetched within its TTL"

    def test_tenants_do_not_share_a_discovered_id_list(self):
        calls: list[str] = []

        def _fake(method, url, **kwargs):
            calls.append(url)
            if "/artifact" in url:
                return _compiled("fld-x", "x")
            # Tenant 2 has an extra schema; tenant 1 must not see it.
            return _listing(
                list(SEEDED)
                + (["sch-tenant-2-only"] if "t2" in kwargs.get("tenant_id", "") else [])
            )

        with patch.object(schema_gateway, "signed_request", _fake):
            schema_gateway.declared_fields("t1")
            t1_resolves = {c for c in calls if "/artifact" in c}
            schema_gateway.declared_fields("t2")
            t2_resolves = {c for c in calls if "/artifact" in c} - t1_resolves

        assert not any("sch-tenant-2-only" in c for c in t1_resolves)
        assert any("sch-tenant-2-only" in c for c in t2_resolves)


class TestBoundedWork:
    def test_page_following_is_bounded_and_reports_when_it_caps(self, caplog):
        """An endless cursor must not spin forever, and a truncated catalog must
        SAY so — a silent cap reads as 'covered everything' when it did not."""
        calls: list[str] = []

        def _fake(method, url, **kwargs):
            calls.append(url)
            if "/artifact" in url:
                return _compiled("fld-x", "x")
            return _listing(["sch-loop"], next_cursor="ALWAYS")

        with patch.object(schema_gateway, "signed_request", _fake):
            schema_gateway.declared_fields("tenant-1")

        listings = [c for c in calls if "/artifact" not in c]
        assert len(listings) <= schema_gateway._MAX_LIST_PAGES
        assert any(
            "truncat" in r.getMessage().lower() or "cap" in r.getMessage().lower()
            for r in caplog.records
        ), "capping the schema list must be logged"
