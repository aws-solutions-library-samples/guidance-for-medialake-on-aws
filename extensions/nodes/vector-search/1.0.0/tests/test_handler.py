"""vector-search 1.0.0: what is asked of the query route, and the node-side filters."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.errors import NodePermanentError as CorePermanent  # noqa: E402
from medialake_node_core.errors import NodeTransientError  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceFailedError,
    ServiceRefusedError,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example.com/v1"
ROUTE_URL = f"{BASE}/indexes/vector-routes/video-visual-segment/query"


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


def _hit(asset_id: str, score: float, rep: str | None = "r1", seg: str = "s1") -> dict[str, Any]:
    return {
        "key": f"{asset_id}#{seg}",
        "score": score,
        "assetId": asset_id,
        "segmentId": seg,
        "representationId": rep,
        "startMs": 0,
        "endMs": 1000,
        "startSeconds": 0.0,
        "endSeconds": 1.0,
        "representation": "visual",
        "modality": "video",
        "granularity": "segment",
        "indexId": "idx-1",
    }


class _Http:
    def __init__(self, hits=None, *, status=200, error=None):
        self.hits = hits if hits is not None else []
        self.status = status
        self.error = error or {}
        self.calls: list[tuple[str, Any]] = []

    def post(self, url: str, json: Any = None, **_: Any) -> _Response:
        self.calls.append((url, json))
        if self.status != 200:
            return _Response(self.status, {"error": self.error})
        k = json["k"]
        return _Response(
            200,
            {
                "data": {
                    "alias": "video-visual-segment",
                    "routeId": "route-1",
                    "strategy": "single",
                    "dimension": 3,
                    "hits": self.hits[:k],
                }
            },
        )


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _ctx(http, subject_assets=("self",), **config) -> NodeContext:
    config = {"routeAlias": "video-visual-segment", "vector": [0.1, 0.2, 0.3], **config}
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_vec",
        correlation_id="c1",
        node_id="vector-search",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-vector-search"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.http = http
    ctx.subject_asset_ids = list(subject_assets)
    return ctx


def _run(ctx):
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


def test_a_plain_query_sends_vector_and_k_and_returns_hits_and_items():
    hits = [_hit("a1", 0.9), _hit("a1", 0.8, seg="s2"), _hit("a2", 0.7, rep="r2")]
    http = _Http(hits)
    out = _run(_ctx(http))
    assert http.calls == [(ROUTE_URL, {"vector": [0.1, 0.2, 0.3], "k": 10})]
    assert out.data["hits"] == hits and out.data["hit_count"] == 3
    assert out.data["items"] == [
        {"asset_id": "a1", "representation_id": "r1"},
        {"asset_id": "a2", "representation_id": "r2"},
    ]
    assert out.data["route_id"] == "route-1" and out.data["dimension"] == 3
    assert (out.data["excluded_self"], out.data["below_min_score"]) == (0, 0)
    assert_output_matches_manifest(out.data, _MANIFEST, handle="matches")


def test_exclude_self_asks_one_more_and_drops_the_subject_hit():
    hits = [_hit("self", 0.99), _hit("a1", 0.9), _hit("a2", 0.8)]
    http = _Http(hits)
    out = _run(_ctx(http, top_k=2, exclude_self=True))
    assert http.calls[0][1]["k"] == 3
    assert [x["assetId"] for x in out.data["hits"]] == ["a1", "a2"]
    assert out.data["excluded_self"] == 1


def test_exclude_self_without_the_subject_in_the_hits_keeps_top_k():
    hits = [_hit("a1", 0.9), _hit("a2", 0.8), _hit("a3", 0.7)]
    out = _run(_ctx(_Http(hits), top_k=2, exclude_self=True))
    assert [x["assetId"] for x in out.data["hits"]] == ["a1", "a2"]
    assert out.data["excluded_self"] == 0


def test_exclude_self_needs_a_subject_asset():
    http = _Http([_hit("a1", 0.9)])
    with pytest.raises(NodePermanentError, match="no subject asset"):
        _run(_ctx(http, subject_assets=(), exclude_self=True))
    assert http.calls == []


def test_min_score_drops_low_hits():
    hits = [_hit("a1", 0.9), _hit("a2", 0.5), _hit("a3", 0.2)]
    out = _run(_ctx(_Http(hits), min_score=0.5))
    assert [x["assetId"] for x in out.data["hits"]] == ["a1", "a2"]
    assert out.data["below_min_score"] == 1


def test_top_k_100_with_exclude_self_asks_for_101():
    hits = [_hit("self", 1.0)] + [_hit(f"a{i}", 0.9 - i / 1000) for i in range(100)]
    http = _Http(hits)
    out = _run(_ctx(http, top_k=100, exclude_self=True))
    assert http.calls[0][1]["k"] == 101
    assert out.data["hit_count"] == 100
    assert "self" not in {x["assetId"] for x in out.data["hits"]}


def test_top_k_over_100_is_refused():
    with pytest.raises(NodePermanentError, match="1 to 100"):
        _run(_ctx(_Http(), top_k=101))


def test_asset_ids_are_sent_as_asset_ids():
    http = _Http([_hit("a1", 0.9)])
    _run(_ctx(http, asset_ids=["a1", "a2", "a1"]))
    assert http.calls[0][1] == {"vector": [0.1, 0.2, 0.3], "k": 10, "assetIds": ["a1", "a2"]}


def test_more_than_100_asset_ids_are_refused():
    with pytest.raises(NodePermanentError, match="at most 100"):
        _run(_ctx(_Http(), asset_ids=[f"a{i}" for i in range(101)]))


def test_an_unknown_alias_is_a_refusal_that_is_not_retried():
    http = _Http(status=404, error={"code": "ROUTE_NOT_FOUND", "message": "no route"})
    with pytest.raises(ServiceRefusedError) as err:
        _run(_ctx(http, routeAlias="nope"))
    assert err.value.status_code == 404 and err.value.code == "ROUTE_NOT_FOUND"
    assert isinstance(err.value, CorePermanent)
    assert not isinstance(err.value, NodeTransientError)
    assert http.calls[0][0] == f"{BASE}/indexes/vector-routes/nope/query"


def test_a_5xx_is_a_transient_error_the_runtime_retries():
    with pytest.raises(ServiceFailedError) as err:
        _run(_ctx(_Http(status=502)))
    assert isinstance(err.value, NodeTransientError) and err.value.status_code == 502


@pytest.mark.parametrize("vector", [[], "", None, "[]"])
def test_an_empty_vector_fails_before_any_call(vector):
    http = _Http()
    with pytest.raises(NodePermanentError, match="vector is empty"):
        _run(_ctx(http, vector=vector))
    assert http.calls == []


def test_a_non_numeric_vector_is_refused():
    with pytest.raises(NodePermanentError, match="non-number"):
        _run(_ctx(_Http(), vector=[0.1, "x"]))


def test_a_json_string_vector_is_read():
    http = _Http([])
    out = _run(_ctx(http, vector="[1, 2.5]"))
    assert http.calls[0][1]["vector"] == [1.0, 2.5]
    assert out.data["hits"] == [] and out.data["items"] == []


def test_an_empty_alias_is_refused():
    with pytest.raises(NodePermanentError, match="routeAlias is empty"):
        _run(_ctx(_Http(), routeAlias=" "))


def test_given_but_empty_asset_ids_match_nothing_and_make_no_call():
    http = _Http([{"assetId": "a1", "score": 0.9}])
    out = _run(_ctx(http, routeAlias="video-visual-segment", vector=[0.1, 0.2, 0.3], asset_ids=[]))
    assert http.calls == []
    assert out.data["hits"] == [] and out.data["items"] == []


def test_unset_asset_ids_is_no_filter():
    http = _Http([{"assetId": "a1", "score": 0.9}])
    _run(_ctx(http, routeAlias="video-visual-segment", vector=[0.1, 0.2, 0.3]))
    assert "assetIds" not in http.calls[0][1]
