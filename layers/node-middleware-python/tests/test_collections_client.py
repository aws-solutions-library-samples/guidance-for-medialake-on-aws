"""``medialake_node_core.collections_client``: the Collections API as a node calls it."""

from __future__ import annotations

from typing import Any

import pytest
from medialake_node_core import service_urls
from medialake_node_core.collections_client import (
    MAX_BULK_ITEMS,
    CollectionsClient,
    collections_endpoint,
    merge_metadata,
    ref_key_of,
    resolve_collection_id,
    resolve_items,
    to_ref,
)
from medialake_node_core.errors import (
    NodeContractError,
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)
from medialake_node_core.refs import parse_ref, ref_key

BASE = "https://api.example.test/v1"


class _Response:
    def __init__(self, status: int = 200, data: Any = None, error: dict | None = None):
        self.status_code = status
        self._payload = {"error": error} if error else {"data": data}
        self.text = ""

    def json(self):
        return self._payload


class _Http:
    """Answers from a queue per (method, path suffix) and records every call."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.answers: dict[tuple[str, str], list[_Response]] = {}

    def will(self, method: str, suffix: str, *responses: _Response) -> None:
        self.answers.setdefault((method, suffix), []).extend(responses)

    def _do(self, method: str, url: str, **kw: Any) -> _Response:
        assert url.startswith(BASE), url
        path = url[len(BASE) :]
        self.calls.append((method, path, kw))
        queue = self.answers.get((method, path))
        assert queue, f"unexpected {method} {path}"
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def get(self, url, **kw):
        return self._do("GET", url, **kw)

    def post(self, url, **kw):
        return self._do("POST", url, **kw)

    def patch(self, url, **kw):
        return self._do("PATCH", url, **kw)

    def delete(self, url, **kw):
        return self._do("DELETE", url, **kw)


@pytest.fixture
def http(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield _Http()
    service_urls.reset_cache()


class TestEndpoint:
    def test_a_base_with_the_stage_is_not_given_a_second(self, http):
        assert collections_endpoint("c1/items") == f"{BASE}/collections/c1/items"

    def test_a_bare_origin_gets_the_stage(self, monkeypatch):
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test")
        service_urls.reset_cache()
        assert collections_endpoint() == f"{BASE}/collections"
        service_urls.reset_cache()


class TestToRef:
    def test_a_string_is_an_asset(self):
        assert to_ref(" ast_1 ") == {"kind": "asset", "assetId": "ast_1"}

    def test_a_reference_and_a_collection_item_are_themselves(self):
        ref = {"kind": "entity", "entityId": "ent_1"}
        assert to_ref(ref) == ref
        assert to_ref({"refKey": "ENTITY#ent_1", "ref": ref}) == ref

    def test_seconds_become_whole_milliseconds_and_the_key_is_exact(self):
        ref = to_ref({"assetId": "ast_a", "start_time": 1.2, "end_time": 5.7})
        assert ref_key(parse_ref(ref)) == "ASEG#ast_a#T#0000000001200000#0000000005700000"

    def test_every_seconds_spelling_is_read(self):
        for row in (
            {"start": 1, "end": 2},
            {"startTime": 1, "endTime": 2},
            {"startSeconds": 1, "endSeconds": 2},
        ):
            assert to_ref({"assetId": "a", **row})["kind"] == "asset_segment"

    def test_a_lane_row_without_an_asset_is_a_part_of_the_default_asset(self):
        ref = to_ref({"start_time": 0, "end_time": 3, "scene_label": "x"}, default_asset_id="ast_s")
        assert ref["assetId"] == "ast_s" and ref["kind"] == "asset_segment"

    def test_a_row_with_a_foreign_kind_is_read_by_its_fields(self):
        # a lane row's own "kind" must not be mistaken for a reference kind
        ref = to_ref({"kind": "scene", "assetId": "a", "start": 0, "end": 1})
        assert ref["kind"] == "asset_segment"

    def test_an_explicit_extent_is_kept(self):
        extent = to_ref({"assetId": "a", "start": 1, "end": 2})["extent"]
        assert to_ref({"assetId": "a", "extent": extent})["extent"] == extent

    def test_a_whole_asset_object(self):
        assert to_ref({"asset_id": "a"}) == {"kind": "asset", "assetId": "a"}

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "  ",
            5,
            {},
            {"start": 0, "end": 1},
            {"assetId": "a", "start": 3, "end": 3},
            {"assetId": "a", "start": -1, "end": 3},
        ],
    )
    def test_what_names_nothing_or_is_not_a_range_is_refused(self, bad):
        with pytest.raises(NodeContractError):
            to_ref(bad)


class TestRefKeyOf:
    def test_a_key_is_itself(self):
        assert ref_key_of("ASEG#a#T#0000000000000000#0000000001000000").startswith("ASEG#")

    def test_an_item_gives_its_ref_key(self):
        assert (
            ref_key_of({"refKey": "ASSET#a", "ref": {"kind": "asset", "assetId": "a"}}) == "ASSET#a"
        )

    def test_a_bare_asset_id(self):
        assert ref_key_of("ast_1") == "ASSET#ast_1"


class TestResolvers:
    def test_the_parameter_wins_then_the_upstream_value(self):
        assert resolve_collection_id({"collectionId": " c1 "}, {"collection_id": "c2"}) == "c1"
        assert resolve_collection_id({}, {"collection_id": "c2"}) == "c2"

    def test_no_collection_is_an_error(self):
        with pytest.raises(NodeContractError, match="No collection"):
            resolve_collection_id({}, {})

    def test_items_come_from_the_parameter_then_the_source_path(self):
        assert resolve_items({"items": ["a"]}, {}) == ["a"]
        data = {"shots": {"rows": [{"start": 0, "end": 1}]}}
        assert resolve_items({"itemsSourcePath": "shots.rows"}, data) == [{"start": 0, "end": 1}]

    def test_one_entry_is_a_list_of_one_and_nothing_is_an_error(self):
        assert resolve_items({"items": "a"}, {}) == ["a"]
        with pytest.raises(NodeContractError, match="resolved to nothing"):
            resolve_items({"itemsSourcePath": "missing"}, {})
        with pytest.raises(NodeContractError, match="must be a list"):
            resolve_items({"items": 5}, {})


class TestMergeMetadata:
    def test_merge_keeps_replace_drops_and_removal_wins_last(self):
        current = {"a": 1, "b": 2}
        assert merge_metadata(current, {"b": 3, "c": 4}) == {"a": 1, "b": 3, "c": 4}
        assert merge_metadata(current, {"c": 4}, mode="replace") == {"c": 4}
        assert merge_metadata(current, {"c": 4}, remove_keys=["a", "c"]) == {"b": 2}
        assert current == {"a": 1, "b": 2}

    def test_an_unknown_mode_is_refused(self):
        with pytest.raises(NodeContractError):
            merge_metadata({}, {}, mode="append")


class TestStatuses:
    def test_a_404_is_permanent_and_says_both_things_it_can_mean(self, http):
        http.will(
            "GET", "/collections/c1", _Response(404, error={"code": "NOT_FOUND", "message": "x"})
        )
        with pytest.raises(NodePermanentError, match="no access"):
            CollectionsClient(http).get("c1")

    @pytest.mark.parametrize(
        ("status", "error"),
        [
            (403, NodeCredentialError),
            (429, NodeThrottledError),
            (503, NodeTransientError),
            (400, NodePermanentError),
        ],
    )
    def test_other_statuses_map_onto_the_contract(self, http, status, error):
        http.will("GET", "/collections/c1", _Response(status, error={"code": "X", "message": "m"}))
        with pytest.raises(error):
            CollectionsClient(http).get("c1")

    def test_the_id_is_quoted(self, http):
        http.will("GET", "/collections/a%2Fb", _Response(200, {"id": "a/b"}))
        assert CollectionsClient(http).get("a/b") == {"id": "a/b"}


class TestListing:
    def test_filters_are_sent_and_empty_ones_are_not(self, http):
        http.will("GET", "/collections", _Response(200, {"items": [], "pagination": {}}))
        CollectionsClient(http).list(parent_id="p", root_only=True, search="", limit=999)
        assert http.calls[0][2]["params"] == {"limit": 100, "parentId": "p", "rootOnly": "true"}

    def test_a_listing_without_items_breaks_the_contract(self, http):
        http.will("GET", "/collections", _Response(200, {"nope": 1}))
        with pytest.raises(NodeContractError):
            CollectionsClient(http).list()

    def test_all_items_pages_to_the_cap_and_reports_the_rest(self, http):
        page1 = {
            "items": [{"refKey": f"ASSET#{i}"} for i in range(200)],
            "pagination": {"nextCursor": "c2"},
        }
        page2 = {
            "items": [{"refKey": f"ASSET#{i}"} for i in range(200, 250)],
            "pagination": {"nextCursor": "c3"},
        }
        http.will("GET", "/collections/c1/items", _Response(200, page1), _Response(200, page2))
        rows, more = CollectionsClient(http).all_items("c1", max_items=250)
        assert len(rows) == 250 and more is True
        assert [c[2]["params"] for c in http.calls] == [
            {"limit": 200},
            {"limit": 50, "cursor": "c2"},
        ]

    def test_all_items_at_the_end_says_nothing_is_left(self, http):
        http.will(
            "GET",
            "/collections/c1/items",
            _Response(200, {"items": [{"refKey": "ASSET#1"}], "pagination": {"nextCursor": None}}),
        )
        assert CollectionsClient(http).all_items("c1", max_items=10) == (
            [{"refKey": "ASSET#1"}],
            False,
        )


class TestUpdate:
    def _current(self, version=3, metadata=None):
        return _Response(200, {"id": "c1", "version": version, "metadata": metadata or {"a": 1}})

    def test_the_write_is_made_at_the_version_read_over_the_merged_metadata(self, http):
        http.will("GET", "/collections/c1", self._current())
        http.will("PATCH", "/collections/c1", _Response(200, {"id": "c1", "version": 4}))
        CollectionsClient(http).update("c1", metadata={"b": 2})
        assert http.calls[1][2]["json"] == {"expectedVersion": 3, "metadata": {"a": 1, "b": 2}}

    def test_a_lost_race_reads_again_and_retries(self, http):
        http.will("GET", "/collections/c1", self._current(3), self._current(4))
        http.will(
            "PATCH",
            "/collections/c1",
            _Response(409, error={"code": "VERSION_CONFLICT", "message": "m"}),
            _Response(200, {"id": "c1", "version": 5}),
        )
        assert CollectionsClient(http).update("c1", name="n")["version"] == 5
        assert [c[2]["json"]["expectedVersion"] for c in http.calls if c[0] == "PATCH"] == [3, 4]

    def test_a_fixed_version_is_tried_once(self, http):
        http.will("GET", "/collections/c1", self._current(4))
        http.will("PATCH", "/collections/c1", _Response(409, error={"code": "V", "message": "m"}))
        with pytest.raises(NodeTransientError, match="not written"):
            CollectionsClient(http).update("c1", name="n", expected_version=3)
        assert http.calls[1][2]["json"]["expectedVersion"] == 3

    def test_a_name_only_update_sends_no_metadata(self, http):
        http.will("GET", "/collections/c1", self._current())
        http.will("PATCH", "/collections/c1", _Response(200, {"id": "c1"}))
        CollectionsClient(http).update("c1", name="n")
        assert http.calls[1][2]["json"] == {"expectedVersion": 3, "name": "n"}

    def test_removal_alone_still_writes_the_metadata(self, http):
        http.will("GET", "/collections/c1", self._current(metadata={"a": 1, "b": 2}))
        http.will("PATCH", "/collections/c1", _Response(200, {"id": "c1"}))
        CollectionsClient(http).update("c1", remove_metadata_keys=["a"])
        assert http.calls[1][2]["json"]["metadata"] == {"b": 2}


class TestBulk:
    def _answer(self, n, **summary):
        return _Response(
            200,
            {
                "results": [{"status": "added"}] * n,
                "items": [{}] * n,
                "summary": {"added": n, "removed": 0, "skipped": 0, "failed": 0, **summary},
            },
        )

    def test_runs_of_250_are_folded_into_one_answer(self, http):
        refs = [{"kind": "asset", "assetId": f"a{i}"} for i in range(MAX_BULK_ITEMS * 2 + 5)]
        http.will(
            "POST", "/collections/c1/items", self._answer(250), self._answer(250), self._answer(5)
        )
        out = CollectionsClient(http).add_items("c1", refs)
        assert [len(c[2]["json"]["items"]) for c in http.calls] == [250, 250, 5]
        assert out["summary"]["added"] == 505 and len(out["results"]) == 505

    def test_remove_posts_ref_keys_to_the_remove_route(self, http):
        http.will("POST", "/collections/c1/items/remove", self._answer(1, added=0, removed=1))
        CollectionsClient(http).remove_items("c1", ["ASSET#a"])
        assert http.calls[0][2]["json"] == {"refKeys": ["ASSET#a"]}

    def test_the_ref_key_is_quoted_in_the_path(self, http):
        http.will("PATCH", "/collections/c1/items/ASSET%23a", _Response(200, {"results": []}))
        CollectionsClient(http).move_item("c1", "ASSET#a", after="ASSET#b")
        assert http.calls[0][2]["json"] == {"after": "ASSET#b"}
