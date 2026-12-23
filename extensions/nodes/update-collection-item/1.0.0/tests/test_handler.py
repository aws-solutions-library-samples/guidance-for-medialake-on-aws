"""update-collection-item 1.0.0: the handler over a fake Collections API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as h
import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodeContractError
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
        node_id="update-collection-item",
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


SEG = "ASEG#a1#T#0000000001000000#0000000002000000"


def test_move_after_a_neighbour(http):
    http.will(
        "PATCH",
        f"/collections/c1/items/{SEG.replace('#', '%23')}",
        _Response(200, {"results": [{"status": "moved"}]}),
    )
    out = _run(http, {"collectionId": "c1", "item": SEG, "after": "ASSET#a2"})
    assert http.calls[0][2]["json"] == {"after": "ASSET#a2"}
    assert out["ref_key"] == SEG and out["action"] == "move"
    assert_output_matches_manifest(out, _MANIFEST, label="move")


def test_move_needs_a_neighbour(http):
    with pytest.raises(NodeContractError, match="after"):
        _run(http, {"collectionId": "c1", "item": SEG})


def test_set_range_sends_a_whole_segment_ref_and_reports_the_new_key(http):
    http.will(
        "PATCH", f"/collections/c1/items/{SEG.replace('#', '%23')}", _Response(200, {"results": []})
    )
    out = _run(
        http,
        {
            "collectionId": "c1",
            "item": SEG,
            "action": "set_range",
            "startSeconds": 3,
            "endSeconds": 5.5,
        },
    )
    body = http.calls[0][2]["json"]["ref"]
    assert body["assetId"] == "a1" and body["extent"]["timeRange"]["start_time"] == {
        "value": 3000,
        "rate": 1000,
    }
    assert out["ref_key"] == "ASEG#a1#T#0000000003000000#0000000005500000"


def test_only_a_segment_has_a_range(http):
    with pytest.raises(NodeContractError, match="segment"):
        _run(
            http,
            {
                "collectionId": "c1",
                "item": "ASSET#a1",
                "action": "set_range",
                "startSeconds": 0,
                "endSeconds": 1,
            },
        )


def test_the_item_may_come_from_a_path(http):
    http.will("PATCH", f"/collections/c1/items/{SEG.replace('#', '%23')}", _Response(200, {}))
    _run(
        http,
        {"collectionId": "c1", "itemSourcePath": "pick.refKey", "before": "ASSET#z"},
        {"pick": {"refKey": SEG}},
    )
    assert http.calls[0][2]["json"] == {"before": "ASSET#z"}


def test_an_unknown_action_is_refused(http):
    with pytest.raises(NodeContractError, match="action"):
        _run(http, {"collectionId": "c1", "item": SEG, "action": "rename"})
