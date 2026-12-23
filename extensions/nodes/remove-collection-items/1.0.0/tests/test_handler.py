"""remove-collection-items 1.0.0: the handler over a fake Collections API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodePermanentError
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
        node_id="remove-collection-items",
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


def _removed(n, **summary):
    return _Response(
        200,
        {
            "results": [{"status": "removed"}] * n,
            "items": [],
            "summary": {"added": 0, "removed": n, "skipped": 0, "failed": 0, **summary},
        },
    )


def test_removes_by_key_asset_id_and_item(http):
    http.will("POST", "/collections/c1/items/remove", _removed(3))
    out = _run(
        http, {"collectionId": "c1", "items": ["ASEG#a#T#1#2", "ast_1", {"refKey": "ENTITY#e1"}]}
    )
    assert http.calls[0][2]["json"] == {"refKeys": ["ASEG#a#T#1#2", "ASSET#ast_1", "ENTITY#e1"]}
    assert out["summary"] == {"removed": 3, "skipped": 0, "failed": 0}
    assert_output_matches_manifest(out, _MANIFEST, label="remove")


def test_remove_all_lists_then_removes_what_it_read(http):
    http.will(
        "GET",
        "/collections/c1/items",
        _Response(200, {"items": [{"refKey": "ASSET#a"}, {"refKey": "ASSET#b"}], "pagination": {}}),
    )
    http.will("POST", "/collections/c1/items/remove", _removed(2))
    out = _run(http, {"collectionId": "c1", "removeAll": True})
    assert out["ref_keys"] == ["ASSET#a", "ASSET#b"] and out["truncated"] is False


def test_remove_all_of_an_empty_collection_calls_nothing_else(http):
    http.will("GET", "/collections/c1/items", _Response(200, {"items": [], "pagination": {}}))
    out = _run(http, {"collectionId": "c1", "removeAll": True})
    assert out["ref_keys"] == [] and [c[0] for c in http.calls] == ["GET"]


def test_skipped_is_a_success_so_a_retry_converges(http):
    http.will(
        "POST",
        "/collections/c1/items/remove",
        _Response(
            200,
            {
                "results": [{"status": "skipped"}],
                "items": [],
                "summary": {"added": 0, "removed": 0, "skipped": 1, "failed": 0},
            },
        ),
    )
    assert _run(http, {"collectionId": "c1", "items": ["a"]})["summary"]["skipped"] == 1


def test_a_failed_entry_fails_the_step(http):
    http.will(
        "POST",
        "/collections/c1/items/remove",
        _Response(
            200,
            {
                "results": [{"status": "failed", "error": {"code": "BAD", "message": "bad key"}}],
                "items": [],
                "summary": {"added": 0, "removed": 0, "skipped": 0, "failed": 1},
            },
        ),
    )
    with pytest.raises(NodePermanentError, match="bad key"):
        _run(http, {"collectionId": "c1", "items": ["a"]})
