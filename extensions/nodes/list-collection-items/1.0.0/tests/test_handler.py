"""list-collection-items 1.0.0: the handler over a fake Collections API."""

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
        node_id="list-collection-items",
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


ROWS = [
    {"kind": "asset", "refKey": "ASSET#a1", "ref": {"kind": "asset", "assetId": "a1"}},
    {
        "kind": "asset_segment",
        "refKey": "ASEG#a1#T#1#2",
        "ref": {"kind": "asset_segment", "assetId": "a1", "extent": {}},
    },
    {"kind": "entity", "refKey": "ENTITY#e1", "ref": {"kind": "entity", "entityId": "e1"}},
    {"kind": "asset", "refKey": "ASSET#a2", "ref": {"kind": "asset", "assetId": "a2"}},
]


def _items(rows, cursor=None):
    return _Response(200, {"items": rows, "pagination": {"nextCursor": cursor}})


def test_lists_in_order_with_refs_and_distinct_assets(http):
    http.will("GET", "/collections/c1/items", _items(ROWS))
    out = _run(http, {"collectionId": "c1"})
    assert [r["refKey"] for r in out["items"]] == [r["refKey"] for r in ROWS]
    assert out["asset_ids"] == ["a1", "a2"] and len(out["refs"]) == 4
    assert out["count"] == 4 and out["truncated"] is False
    assert_output_matches_manifest(out, _MANIFEST, label="items")


def test_kinds_filter(http):
    http.will("GET", "/collections/c1/items", _items(ROWS))
    out = _run(http, {"collectionId": "c1", "kinds": ["asset_segment"]})
    assert [r["kind"] for r in out["items"]] == ["asset_segment"]


def test_the_cap_truncates(http):
    http.will("GET", "/collections/c1/items", _items(ROWS[:2], "next"))
    out = _run(http, {"collectionId": "c1", "maxItems": 2})
    assert out["count"] == 2 and out["truncated"] is True


def test_include_excluded_reads_the_excluded_listing(http):
    http.will("GET", "/collections/c1/items/excluded", _items([]))
    assert _run(http, {"collectionId": "c1", "includeExcluded": True})["items"] == []
