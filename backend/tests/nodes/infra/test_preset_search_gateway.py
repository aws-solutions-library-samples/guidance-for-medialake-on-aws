"""PresetSearchGateway — the mandatory scope predicate, sort chain, and cursors.

The predicate is the reason this file exists. Presets are the first entity whose one
query must span a tenant partition AND a shared catalog:

    owner_tenant_id = {caller}  OR  origin IN (system, platform)

That ``OR`` is exactly the shape that leaks cross-tenant when it drifts, so the tests
assert it is present on EVERY query shape and that no caller-supplied parameter can
widen it.

"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.infra.preset_search_gateway import (  # noqa: E402
    PresetSearchGateway,
    PresetSearchUnavailableError,
)
from nodes.infra.preset_search_mappings import (  # noqa: E402
    INDEX_PRESETS,
    PRESETS_MAPPING,
    preset_doc_key,
)

TENANT_A = "tenant-aaaa"
TENANT_B = "tenant-bbbb"


def _hit(**overrides):
    source = {
        "doc_key": "TENANT#tenant-aaaa#NODES#PRESET#mediaconvert-submit#my-preset",
        "preset_id": "my-preset",
        "node_id": "mediaconvert-submit",
        "name": "My Preset",
        "description": "",
        "icon": "",
        "origin": "tenant",
        "owner_tenant_id": TENANT_A,
        "tags": [],
        "node_version_range": "^2.0.0",
        "target_node_version": "2.0.0",
        "partial": False,
        "configuration": {"codec": "H264"},
        "revision": 0,
        "latest_version": None,
        "deprecated": False,
        "deleted": False,
        "created_by": "",
        "created_at": "",
        "updated_at": "",
    }
    source.update(overrides)
    return {"_source": source, "sort": ["My Preset", source["doc_key"]]}


def _gateway(hits=None, side_effect=None):
    client = MagicMock()
    if side_effect is not None:
        client.search.side_effect = side_effect
    else:
        client.search.return_value = {"hits": {"hits": hits if hits is not None else []}}
    return PresetSearchGateway(client=client), client


def _body(client):
    call = client.search.call_args
    return call.kwargs.get("body") or call[1].get("body")


def _filters(client):
    return _body(client)["query"]["bool"]["filter"]


class TestScopePredicate:
    """Tenant isolation, on every scope."""

    def test_mine_narrows_to_the_callers_own_presets(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, scope="mine")
        assert {"term": {"owner_tenant_id": TENANT_A}} in _filters(client)

    def test_shared_narrows_to_the_system_platform_catalog(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, scope="shared")
        assert {"terms": {"origin": ["system", "platform"]}} in _filters(client)
        # And NOT the tenant's own — `shared` means the catalog, not everything.
        assert {"term": {"owner_tenant_id": TENANT_A}} not in _filters(client)

    def test_all_is_the_union_of_exactly_those_two(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, scope="all")
        clause = next(f for f in _filters(client) if "bool" in f)
        should = clause["bool"]["should"]
        assert {"term": {"owner_tenant_id": TENANT_A}} in should
        assert {"terms": {"origin": ["system", "platform"]}} in should
        # `minimum_should_match` is what makes this a filter rather than a scorer —
        # without it the clause matches every document.
        assert clause["bool"]["minimum_should_match"] == 1

    def test_no_scope_ever_omits_the_predicate(self):
        """Including values that are not valid scopes at all."""
        for scope in ("mine", "shared", "all", "", "everything", "../../etc", None):
            gw, client = _gateway()
            gw.search_presets(tenant_id=TENANT_A, scope=scope)  # type: ignore[arg-type]
            filters = _filters(client)
            mentions_tenancy = any(
                "owner_tenant_id" in json.dumps(f) or "origin" in json.dumps(f) for f in filters
            )
            assert mentions_tenancy, f"scope={scope!r} produced no visibility predicate"

    def test_an_unknown_scope_falls_back_to_the_NARROWEST(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, scope="everything")
        # Falls back to `mine`, never to `all` — an unrecognised value must not be a
        # way to widen visibility.
        assert {"term": {"owner_tenant_id": TENANT_A}} in _filters(client)

    def test_an_empty_tenant_id_collapses_to_shared_not_to_unfiltered(self):
        """A platform-plane caller with no tenant context must not see every tenant."""
        gw, client = _gateway()
        gw.search_presets(tenant_id="", scope="all")
        filters = _filters(client)
        assert {"terms": {"origin": ["system", "platform"]}} in filters
        assert not any('"owner_tenant_id": ""' in json.dumps(f) for f in filters)

    def test_a_caller_filter_cannot_widen_the_predicate(self):
        """`origin` narrows within what the predicate allows; it does not replace it."""
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, scope="mine", origin=["system", "tenant"])
        filters = _filters(client)
        assert {"term": {"owner_tenant_id": TENANT_A}} in filters
        assert {"terms": {"origin": ["system", "tenant"]}} in filters

    def test_several_node_ids_are_OR_ed_not_replaced(self):
        """The node axis is a real multi-select, so it must reach OpenSearch as
        ``terms``. As ``term`` it would either match nothing or silently honour
        one value, which is what made the UI control behave like a radio group."""
        gw, client = _gateway()
        gw.search_presets(
            tenant_id=TENANT_A, scope="shared", node_id=["mediaconvert-submit", "audio-proxy"]
        )
        assert {"terms": {"node_id": ["mediaconvert-submit", "audio-proxy"]}} in _filters(client)

    def test_one_node_id_is_still_a_list(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, node_id=["mediaconvert-submit"])
        assert {"terms": {"node_id": ["mediaconvert-submit"]}} in _filters(client)

    def test_facets_carry_the_same_predicate(self):
        gw, client = _gateway()
        client.search.return_value = {"aggregations": {}}
        gw.preset_facets(tenant_id=TENANT_A, scope="mine")
        assert {"term": {"owner_tenant_id": TENANT_A}} in _filters(client)


class TestHardExclusions:
    def test_tombstones_are_never_returned(self):
        """Not a caller choice — no read should offer a deleted preset for use."""
        for include_deprecated in (True, False):
            gw, client = _gateway()
            gw.search_presets(tenant_id=TENANT_A, include_deprecated=include_deprecated)
            assert {"term": {"deleted": False}} in _filters(client)

    def test_deprecated_is_a_caller_choice(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, include_deprecated=False)
        assert {"term": {"deprecated": False}} in _filters(client)

        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, include_deprecated=True)
        assert {"term": {"deprecated": False}} not in _filters(client)


class TestSortChain:
    def test_every_sort_appends_the_unique_key(self):
        """`search_after` needs a total order or a tied row is duplicated/skipped."""
        for field in ("name", "updated_at", "origin", "node_id", "revision"):
            gw, client = _gateway()
            gw.search_presets(tenant_id=TENANT_A, sort_by=field)
            sort = _body(client)["sort"]
            assert len(sort) == 2, f"{field} sorted without a tiebreak"
            assert "doc_key" in sort[-1]

    def test_name_sorts_on_the_keyword_subfield(self):
        # `name` is `text` (it is what the query matches) and text has no doc values.
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, sort_by="name")
        assert "name.keyword" in _body(client)["sort"][0]

    def test_an_unknown_sort_field_degrades_to_the_default(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, sort_by="; DROP", sort_order="sideways")
        sort = _body(client)["sort"]
        assert "name.keyword" in sort[0]
        assert sort[0]["name.keyword"]["order"] == "asc"


class TestCursors:
    def test_a_cursor_is_minted_only_for_a_FULL_page(self):
        # Minting one for any non-empty page tells the client another page exists on
        # the last page, so every caller makes one wasted request.
        gw, client = _gateway(hits=[_hit()])
        _, cursor = gw.search_presets(tenant_id=TENANT_A, page_size=10)
        assert cursor is None

        gw, client = _gateway(hits=[_hit(), _hit()])
        _, cursor = gw.search_presets(tenant_id=TENANT_A, page_size=2)
        assert cursor is not None

    def test_a_cursor_round_trips_into_search_after(self):
        gw, client = _gateway(hits=[_hit(), _hit()])
        _, cursor = gw.search_presets(tenant_id=TENANT_A, page_size=2)

        gw2, client2 = _gateway()
        gw2.search_presets(tenant_id=TENANT_A, page_size=2, next_cursor=cursor)
        assert _body(client2)["search_after"] == ["My Preset", _hit()["_source"]["doc_key"]]

    def test_a_cursor_from_a_different_sort_is_discarded_not_forwarded(self):
        """Length mismatch means it was minted against a different sort chain.

        Forwarding it would make OpenSearch reject the whole search; discarding it
        degrades to re-reading page one.
        """
        stale = base64.b64encode(json.dumps(["only-one-value"]).encode()).decode()
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, next_cursor=stale)
        assert "search_after" not in _body(client)

    def test_a_garbage_cursor_is_discarded(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, next_cursor="not-base64-at-all!!")
        assert "search_after" not in _body(client)


class TestFacetShape:
    """The facets payload is a client contract: ``{value, count}`` per bucket.

    The library page builds its filter options from these buckets and derives the
    origin label from ``value``. Nothing pinned the aggregation-to-bucket transform
    before, and the page shipped typed against bare strings — this is the seam that
    drift crossed unnoticed.
    """

    def test_buckets_are_value_count_pairs(self):
        gw, client = _gateway()
        client.search.return_value = {
            "aggregations": {
                "nodes": {"buckets": [{"key": "mediaconvert-submit", "doc_count": 4}]},
                "origins": {
                    "buckets": [
                        {"key": "system", "doc_count": 4},
                        {"key": "platform", "doc_count": 2},
                    ]
                },
                "tags": {"buckets": []},
            }
        }
        facets = gw.preset_facets(tenant_id=TENANT_A, scope="shared")
        assert facets == {
            "nodes": [{"value": "mediaconvert-submit", "count": 4}],
            "origins": [
                {"value": "system", "count": 4},
                {"value": "platform", "count": 2},
            ],
            "tags": [],
        }

    def test_blank_keys_are_dropped_and_missing_axes_are_empty(self):
        """A blank bucket would render an unlabelled option; an absent aggregation
        (index exists but the axis has no values) must still yield the axis."""
        gw, client = _gateway()
        client.search.return_value = {
            "aggregations": {"origins": {"buckets": [{"key": "  ", "doc_count": 1}]}}
        }
        facets = gw.preset_facets(tenant_id=TENANT_A, scope="mine")
        assert facets == {"nodes": [], "origins": [], "tags": []}

    def test_a_missing_index_yields_empty_axes_not_an_outage(self):
        """No index yet (fresh deploy) is not the same as search being down: the
        route treats the latter as degradation, and the page shows the fallback
        origins for the former."""
        gw, client = _gateway()
        from opensearchpy.exceptions import NotFoundError

        client.search.side_effect = NotFoundError(404, "index_not_found_exception", {})
        assert gw.preset_facets(tenant_id=TENANT_A) == {"nodes": [], "origins": [], "tags": []}


class TestHitHydration:
    """A document the indexer wrote with ``null`` dates must still read back.

    The indexer maps an empty table string to ``null`` for the ``date`` mapping;
    ``NodePreset.updated_at`` is a ``str``. One such hit used to fail the whole
    page — every shared-scope library read became a 400 after a seeder metadata
    refresh. The write is fixed at the repository; this pins the read.
    """

    def test_a_null_dated_hit_reads_back_with_empty_strings(self):
        gw, client = _gateway(
            hits=[
                _hit(preset_id="ok", updated_at="2026-09-11T12:52:55Z"),
                _hit(preset_id="refreshed", updated_at=None, created_at=None, icon=None),
            ]
        )
        presets, _ = gw.search_presets(tenant_id=TENANT_A, scope="shared")
        by_id = {p.preset_id: p for p in presets}
        assert set(by_id) == {"ok", "refreshed"}
        assert by_id["refreshed"].updated_at == ""
        assert by_id["refreshed"].created_at == ""
        assert by_id["ok"].updated_at == "2026-09-11T12:52:55Z"


class TestDegradation:
    def test_a_missing_index_is_an_empty_page_not_an_error(self):
        from opensearchpy.exceptions import NotFoundError

        gw, _ = _gateway(side_effect=NotFoundError(404, "index_not_found", {}))
        presets, cursor = gw.search_presets(tenant_id=TENANT_A)
        assert presets == []
        assert cursor is None

    def test_a_real_failure_raises_so_the_route_can_fall_back(self):
        from opensearchpy.exceptions import OpenSearchException

        gw, _ = _gateway(side_effect=OpenSearchException("cluster on fire"))
        with pytest.raises(PresetSearchUnavailableError):
            gw.search_presets(tenant_id=TENANT_A)

    def test_ensure_index_never_raises(self):
        """The indexer must keep draining its stream even with degraded convergence."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.indices.put_index_template.side_effect = OpenSearchException("no perms")
        client.indices.exists.side_effect = OpenSearchException("nope")
        PresetSearchGateway(client=client).ensure_index()  # must not raise


class TestSearchRelevance:
    def test_name_outranks_description(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, search="proxy")
        fields = _body(client)["query"]["bool"]["must"][0]["multi_match"]["fields"]
        assert fields[0] == "name^3"
        assert "description" in fields
        # node_id included so typing a node type narrows the library.
        assert "node_id" in fields

    def test_no_query_matches_all_rather_than_nothing(self):
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A)
        assert _body(client)["query"]["bool"]["must"] == [{"match_all": {}}]

    def test_tags_are_ANDed(self):
        # "tagged proxy AND web" is the useful reading of two selected tags.
        gw, client = _gateway()
        gw.search_presets(tenant_id=TENANT_A, tags=["proxy", "web"])
        filters = _filters(client)
        assert {"term": {"tags": "proxy"}} in filters
        assert {"term": {"tags": "web"}} in filters


class TestMapping:
    def test_configuration_is_stored_but_not_indexed(self):
        """Its key space is unbounded (per-node manifest fields), so indexing it
        would either explode the mapping or fail every write under strict mode."""
        config = PRESETS_MAPPING["mappings"]["properties"]["configuration"]
        assert config["enabled"] is False

    def test_the_index_name_matches_the_existing_nodes_FGAC_pattern(self):
        # The nodes category grants ["nodes", "nodes-*"]; an underscore spelling
        # would need a data_plane_stack change and a new role.
        assert INDEX_PRESETS == "nodes-presets"
        assert INDEX_PRESETS.startswith("nodes-")

    def test_doc_key_distinguishes_a_tenant_copy_from_its_system_source(self):
        """Anything narrower would collapse the two into one document."""
        sk = "PRESET#mediaconvert-submit#web-proxy"
        assert preset_doc_key("SYSTEM#NODES", sk) != preset_doc_key(f"TENANT#{TENANT_A}#NODES", sk)

    def test_name_has_a_keyword_subfield_for_sorting(self):
        name = PRESETS_MAPPING["mappings"]["properties"]["name"]
        assert name["type"] == "text"
        assert name["fields"]["keyword"]["type"] == "keyword"
