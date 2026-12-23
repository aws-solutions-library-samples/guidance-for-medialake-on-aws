"""search-assets 1.0.0 — what is asked of POST /search, and how the hits come back."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import MAX_PAGES, handler, hit_to_item, parse_limit  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.errors import classify_error  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Http:
    def __init__(self, *responses: _Response) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _ctx(config: dict[str, Any], http: _Http | None) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p",
        execution_id="exec-1",
        instance_id="n_search",
        correlation_id="c1",
        node_id="search-assets",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-search-assets"),
        data_bucket="data",
        execution_prefix="executions/t1/p/exec-1/",
    )
    ctx.http = http
    return ctx


def _asset(n: int, purposes: tuple[str, ...] = ("source/original",)) -> dict[str, Any]:
    return {
        "documentKind": "asset",
        "assetId": f"a{n}",
        "title": f"Asset {n}",
        "assetType": "video",
        "score": 1.5,
        "representations": [{"representationId": f"r{n}", "purposes": [p]} for p in purposes],
    }


def _moment(n: int) -> dict[str, Any]:
    return {
        "documentKind": "segment",
        "assetId": f"a{n}",
        "segmentId": f"s{n}",
        "startMs": 1000,
        "endMs": 5000,
        "assetTitle": f"Asset {n}",
        "assetType": "video",
        "score": 0.5,
        "owningAsset": {"representations": [{"purposes": ["proxy/viewing"]}]},
    }


def _page(
    items: list[dict[str, Any]],
    cursor: str | None = None,
    *,
    partial: bool = False,
    profile: str = "p1",
):
    return _Response(
        200,
        {
            "data": {
                "items": items,
                "pagination": {"nextCursor": cursor, "hasMore": bool(cursor), "pageSize": 100},
                # The route names the profile it ran (``SearchPlan.as_dict``).
                "searchPlan": {"partial": partial, "profile": {"profileId": profile}},
            }
        },
    )


def _error(status: int, code: str) -> _Response:
    return _Response(status, {"error": {"code": code, "message": f"{code} message"}})


def _run(config: dict[str, Any], *responses: _Response):
    http = _Http(*responses)
    out = handler.__wrapped__(_ctx(config, http), NodeInput(data={})).data
    return out, http


def test_no_hits_continues_with_an_empty_list():
    out, http = _run({"query": "cats"}, _page([]))
    assert out["items"] == []
    assert (out["count_assets"], out["count_moments"]) == (0, 0)
    assert out["truncated"] is False and out["partial"] is False
    assert http.calls[0]["url"] == "https://api.example.test/v1/search"
    assert_output_matches_manifest(out, _MANIFEST, handle="results", label="empty")


def test_no_hits_fails_when_asked():
    with pytest.raises(NodePermanentError, match="found nothing"):
        _run({"fail_when_empty": True}, _page([]))


def test_hits_are_kept_when_fail_when_empty_is_on():
    out, _ = _run({"fail_when_empty": True}, _page([_asset(1)]))
    assert out["count_assets"] == 1


def test_one_page_maps_each_hit_to_an_item():
    out, http = _run(
        {"query": "cats", "profile": "p1", "sort": "created_at", "order": "asc"},
        _page([_asset(1), _asset(2)]),
    )
    assert out["items"][0] == {
        "asset_id": "a1",
        "purposes": [],
        "kind": "asset",
        "score": 1.5,
        "name": "Asset 1",
        "asset_type": "video",
    }
    assert [i["asset_id"] for i in out["items"]] == ["a1", "a2"]
    assert out["count_assets"] == 2
    body = http.calls[0]["json"]
    assert body == {
        "q": "cats",
        "pageSize": 50,
        "sort": "created_at",
        "order": "asc",
        "types": ["asset"],
        "profileId": "p1",
    }
    assert len(http.calls) == 1
    assert_output_matches_manifest(out, _MANIFEST, handle="results", label="one page")


def test_several_pages_follow_the_cursor():
    pages = [
        _page([_asset(i) for i in range(0, 100)], "c1"),
        _page([_asset(i) for i in range(100, 200)], "c2"),
        _page([_asset(i) for i in range(200, 250)], None),
    ]
    out, http = _run({"limit": 250}, *pages)
    assert len(out["items"]) == 250
    assert [c["json"].get("cursor") for c in http.calls] == [None, "c1", "c2"]
    assert [c["json"]["pageSize"] for c in http.calls] == [100, 100, 50]
    assert out["truncated"] is False
    assert_output_matches_manifest(out, _MANIFEST, handle="results", label="pages")


def test_limit_that_is_not_a_multiple_of_100_asks_for_the_remainder_and_cuts():
    pages = [
        _page([_asset(i) for i in range(100)], "c1"),
        _page([_asset(i) for i in range(100, 130)], "c2"),
    ]
    out, http = _run({"limit": 130}, *pages)
    assert len(out["items"]) == 130
    assert [c["json"]["pageSize"] for c in http.calls] == [100, 30]
    assert out["truncated"] is True  # the service still had more


def test_a_page_longer_than_asked_is_trimmed_to_the_limit():
    out, _ = _run({"limit": 2}, _page([_asset(1), _asset(2), _asset(3)]))
    assert [i["asset_id"] for i in out["items"]] == ["a1", "a2"]
    assert out["truncated"] is True


def test_a_cursor_that_does_not_advance_stops_the_loop():
    out, http = _run({"limit": 300}, _page([_asset(1)], "c1"), _page([_asset(2)], "c1"))
    assert len(http.calls) == 2
    assert out["truncated"] is False


def test_page_count_is_capped():
    pages = [_page([_asset(i)], f"c{i}") for i in range(MAX_PAGES + 5)]
    out, http = _run({"limit": 1000}, *pages)
    assert len(http.calls) == MAX_PAGES
    assert out["truncated"] is True


def test_moments_off_asks_for_assets_only():
    _, http = _run({"include_moments": False}, _page([_asset(1)]))
    assert http.calls[0]["json"]["types"] == ["asset"]
    assert "mergeMoments" not in http.calls[0]["json"]


def test_moments_on_asks_for_both_and_returns_refs():
    out, http = _run({"include_moments": True}, _page([_asset(1), _moment(2), _moment(2)]))
    assert http.calls[0]["json"]["types"] == ["asset", "segment"]
    kinds = [i["kind"] for i in out["items"]]
    assert kinds == ["asset", "moment", "moment"]  # two moments of one asset are both kept
    assert out["items"][1]["ref"] == {"segment_id": "s2", "start_ms": 1000, "end_ms": 5000}
    assert out["items"][1]["purposes"] == []  # no purposes filter: the item names none
    assert "ref" not in out["items"][0]
    assert (out["count_assets"], out["count_moments"]) == (1, 2)
    assert_output_matches_manifest(out, _MANIFEST, handle="results", label="moments")


def test_entity_rows_are_not_items():
    entity = {"documentKind": "entity", "entityId": "e1", "score": 1}
    out, _ = _run({"include_moments": True}, _page([entity, _asset(1)]))
    assert [i["asset_id"] for i in out["items"]] == ["a1"]


def test_purposes_filter_drops_hits_and_stamps_the_match():
    hits = [
        _asset(1, ("source/original", "proxy/viewing")),
        _asset(2, ("proxy/viewing",)),
        _asset(3, ("master/mezzanine",)),
    ]
    out, _ = _run({"purposes": ["source/original", "master/mezzanine"]}, _page(hits))
    assert [(i["asset_id"], i["purposes"]) for i in out["items"]] == [
        ("a1", ["source/original"]),
        ("a3", ["master/mezzanine"]),
    ]
    assert out["count_assets"] == 2


def test_purposes_filter_leaving_nothing_can_fail_the_step():
    with pytest.raises(NodePermanentError):
        _run({"purposes": "master/mezzanine", "fail_when_empty": True}, _page([_asset(1)]))


def test_filters_and_semantic_are_passed_on():
    filters = {"values": {"asset.assetType": ["video"]}, "collectionId": "c-1"}
    _, http = _run({"filters": filters, "semantic": "off"}, _page([]))
    assert http.calls[0]["json"]["filters"] == filters
    assert http.calls[0]["json"]["semantic"] is False
    _, http = _run({"filters": '{"presence": {"x": "exists"}}', "semantic": "profile"}, _page([]))
    assert http.calls[0]["json"]["filters"] == {"presence": {"x": "exists"}}
    assert "semantic" not in http.calls[0]["json"]


def test_a_bad_filter_is_a_400_and_is_not_retried():
    with pytest.raises(Exception) as caught:
        _run({"filters": {"nope": 1}}, _error(400, "VALIDATION_ERROR"))
    assert caught.value.status_code == 400
    assert caught.value.code == "VALIDATION_ERROR"
    cls, classified = classify_error(caught.value)
    assert classified and not cls.retryable


def test_a_5xx_is_retried():
    with pytest.raises(Exception) as caught:
        _run({}, _error(502, "BAD_GATEWAY"))
    assert isinstance(caught.value, NodeTransientError)
    assert classify_error(caught.value)[0].retryable


def test_a_missing_profile_is_not_retried():
    with pytest.raises(NodePermanentError, match="no search profile"):
        _run({}, _error(503, "PROFILE_UNAVAILABLE"))


def test_partial_is_passed_through():
    out, _ = _run({}, _page([_asset(1)], partial=True))
    assert out["partial"] is True


def test_a_large_result_fails_and_emits_nothing():
    big = [dict(_asset(i), title="x" * 400) for i in range(400)]
    ctx = _ctx(
        {"limit": 400},
        _Http(
            _page(big[:100], "c1"),
            _page(big[100:200], "c2"),
            _page(big[200:300], "c3"),
            _page(big[300:], None),
        ),
    )
    with pytest.raises(NodePermanentError, match="Lower limit"):
        handler.__wrapped__(ctx, NodeInput(data={}))


def test_a_response_without_items_is_a_contract_error():
    with pytest.raises(NodeContractError):
        _run({}, _Response(200, {"data": {}}))


@pytest.mark.parametrize("raw", [0, 1001, "abc", -3])
def test_a_bad_limit_is_refused(raw):
    with pytest.raises(NodeContractError):
        parse_limit(raw)


def test_limit_defaults_to_50_and_reads_strings():
    assert parse_limit(None) == 50 and parse_limit("") == 50 and parse_limit("200") == 200


def test_hit_without_an_asset_is_not_an_item():
    assert hit_to_item({"documentKind": "asset"}, None) is None


def test_the_text_false_is_off_and_junk_fails_the_step():
    _, http = _run({"include_moments": "false"}, _page([_asset(1)]))
    assert http.calls[0]["json"]["types"] == ["asset"]
    out, _ = _run({"fail_when_empty": "FALSE"}, _page([]))
    assert out["items"] == []
    with pytest.raises(NodePermanentError, match="fail_when_empty must be true or false"):
        _run({"fail_when_empty": "maybe"}, _page([]))


def test_an_unfiltered_search_names_no_purposes_on_its_items():
    hit = _asset(1, ("source/original", "proxy/reframe", "master/mezzanine"))
    out, _ = _run({}, _page([hit]))
    assert out["items"][0]["purposes"] == []


def test_a_filtered_search_names_only_the_matching_purposes():
    hit = _asset(1, ("source/original", "proxy/reframe", "master/mezzanine"))
    out, _ = _run({"purposes": ["proxy/reframe"]}, _page([hit]))
    assert out["items"][0]["purposes"] == ["proxy/reframe"]


def test_a_given_but_empty_purposes_filter_keeps_no_hit():
    out, _ = _run({"purposes": []}, _page([_asset(1)]))
    assert out["items"] == []
    with pytest.raises(NodePermanentError):
        _run({"purposes": [], "fail_when_empty": True}, _page([_asset(1)]))
    out, _ = _run({}, _page([_asset(1)]))  # not set: no filter
    assert len(out["items"]) == 1


def test_a_named_profile_the_search_did_not_use_fails_the_step():
    with pytest.raises(NodePermanentError, match="'does-not-exist' is not available"):
        _run({"profile": "does-not-exist"}, _page([_asset(1)], profile="system-content-search"))


def test_a_named_profile_the_search_used_is_served():
    out, _ = _run({"profile": "p1"}, _page([_asset(1)], profile="p1"))
    assert len(out["items"]) == 1


def test_no_named_profile_takes_whatever_the_search_used():
    out, _ = _run({}, _page([_asset(1)], profile="system-content-search"))
    assert len(out["items"]) == 1


def test_a_padded_profile_is_sent_stripped_and_checked():
    out, http = _run({"profile": "  p1 "}, _page([_asset(1)], profile="p1"))
    assert http.calls[0]["json"]["profileId"] == "p1"
    assert len(out["items"]) == 1


def test_a_blank_profile_means_none():
    _, http = _run({"profile": "   "}, _page([_asset(1)], profile="system-content-search"))
    assert "profileId" not in http.calls[0]["json"]
