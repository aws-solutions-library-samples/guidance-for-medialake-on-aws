"""list-collections 1.0.0: the handler over a fake Collections API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core import service_urls
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

BASE = "https://api.example.test/v1"
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class _Response:
    def __init__(self, status: int = 200, data: Any = None, error: dict | None = None):
        self.status_code = status
        self._payload = {"error": error} if error else {"data": data}
        self.text = ""

    def json(self):
        return self._payload


class _Http:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.answers: dict[tuple[str, str], list[_Response]] = {}

    def will(self, method: str, path: str, *responses: _Response) -> None:
        self.answers.setdefault((method, path), []).extend(responses)

    def _do(self, method: str, url: str, **kw: Any) -> _Response:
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


def _ctx(http, config=None, subjects=()):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="list-collections",
        instance_id="n_1",
        version="1.0.0",
        node_run_id="nr-1",
        config=dict(config or {}),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    ctx.http = http
    ctx.subject_asset_ids = list(subjects)
    return ctx


def _run(http, config=None, data=None, subjects=()):
    return h.handler.__wrapped__(_ctx(http, config, subjects), NodeInput(data=data or {})).data


COLLECTION = {"id": "c1", "name": "Reel", "version": 3, "metadata": {"a": 1}, "parentId": None}


def _page(ids, cursor=None):
    return _Response(200, {"items": [{"id": i} for i in ids], "pagination": {"nextCursor": cursor}})


def test_lists_and_follows_the_cursor(http):
    http.will("GET", "/collections", _page(["a", "b"], "n1"), _page(["c"]))
    out = _run(http, {"maxCollections": 10, "search": "reel", "rootOnly": True})
    assert (
        out["collection_ids"] == ["a", "b", "c"] and out["count"] == 3 and out["truncated"] is False
    )
    assert http.calls[0][2]["params"] == {"limit": 10, "search": "reel", "rootOnly": "true"}
    assert http.calls[1][2]["params"]["cursor"] == "n1"
    assert_output_matches_manifest(out, _MANIFEST, label="list")


def test_stops_at_the_cap_and_says_so(http):
    http.will("GET", "/collections", _page(["a", "b"], "more"))
    out = _run(http, {"maxCollections": 2})
    assert out["count"] == 2 and out["truncated"] is True
    assert len(http.calls) == 1


def test_an_empty_listing_is_a_success(http):
    http.will("GET", "/collections", _page([]))
    assert _run(http, {})["collections"] == []
