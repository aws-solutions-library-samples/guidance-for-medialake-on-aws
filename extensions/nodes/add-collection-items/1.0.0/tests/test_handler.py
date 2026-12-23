"""add-collection-items 1.0.0: the handler over a fake Collections API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodeContractError, NodePermanentError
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
        node_id="add-collection-items",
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


def _added(n, **summary):
    return _Response(
        200,
        {
            "results": [{"status": "added"}] * n,
            "items": [{}] * n,
            "summary": {"added": n, "removed": 0, "skipped": 0, "failed": 0, **summary},
        },
    )


def test_adds_assets_and_segments_from_a_lane(http):
    http.will("POST", "/collections/c1/items", _added(1), _added(2))
    rows = [
        {"start_time": 0, "end_time": 2.5, "scene_label": "x"},
        {"start_time": 3, "end_time": 4},
    ]
    _run(
        http,
        {"collectionId": "c1", "items": ["a9"], "itemsSourcePath": "ignored"},
        {},
        subjects=["s1"],
    )
    assert http.calls[0][2]["json"]["items"] == [{"kind": "asset", "assetId": "a9"}]
    out = _run(
        http, {"collectionId": "c1", "itemsSourcePath": "scenes"}, {"scenes": rows}, subjects=["s1"]
    )
    sent = http.calls[1][2]["json"]["items"]
    assert [r["assetId"] for r in sent] == ["s1", "s1"] and sent[0]["kind"] == "asset_segment"
    assert sent[0]["extent"]["timeRange"]["duration"] == {"value": 2500, "rate": 1000}
    assert out["summary"]["added"] == 2 and out["refs"] == sent
    assert_output_matches_manifest(out, _MANIFEST, label="add")


def test_duplicates_in_one_call_are_sent_once(http):
    http.will("POST", "/collections/c1/items", _added(1))
    _run(http, {"collectionId": "c1", "items": ["a", {"assetId": "a"}, "a"]})
    assert len(http.calls[0][2]["json"]["items"]) == 1


def test_a_lane_row_with_two_subjects_has_no_default_asset(http):
    with pytest.raises(NodeContractError, match="names no asset"):
        _run(http, {"collectionId": "c1", "items": [{"start": 0, "end": 1}]}, subjects=["s1", "s2"])
    assert http.calls == []


def test_failed_entries_fail_the_step_unless_allowed(http):
    failed = _Response(
        200,
        {
            "results": [
                {"status": "added"},
                {"status": "failed", "error": {"code": "NOT_FOUND", "message": "no such asset"}},
            ],
            "items": [{}],
            "summary": {"added": 1, "removed": 0, "skipped": 0, "failed": 1},
        },
    )
    http.will("POST", "/collections/c1/items", failed)
    with pytest.raises(NodePermanentError, match="no such asset"):
        _run(http, {"collectionId": "c1", "items": ["a", "b"]})
    out = _run(http, {"collectionId": "c1", "items": ["a", "b"], "failOnItemErrors": False})
    assert out["summary"]["failed"] == 1


def test_no_items_is_a_contract_error(http):
    with pytest.raises(NodeContractError, match="No items"):
        _run(http, {"collectionId": "c1"})
