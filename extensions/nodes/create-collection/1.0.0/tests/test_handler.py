"""create-collection 1.0.0: the handler over a fake Collections API."""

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
        node_id="create-collection",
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


def test_creates_with_what_was_given_and_nothing_else(http):
    http.will("POST", "/collections", _Response(201, {**COLLECTION, "id": "new"}))
    out = _run(http, {"name": " Reel ", "typeId": "", "metadata": {"a": 1}, "description": ""})
    assert http.calls[0][2]["json"] == {"name": "Reel", "metadata": {"a": 1}}
    assert out["collection_id"] == "new" and out["created"] is True
    assert_output_matches_manifest(out, _MANIFEST, label="create")


def test_the_name_may_come_from_a_path(http):
    http.will("POST", "/collections", _Response(201, COLLECTION))
    _run(http, {"nameSourcePath": "scene.title"}, {"scene": {"title": "Opening"}})
    assert http.calls[0][2]["json"]["name"] == "Opening"


def test_no_name_is_a_contract_error(http):
    with pytest.raises(NodeContractError, match="No name"):
        _run(http, {})


def test_a_bad_owner_is_refused_before_any_call(http):
    with pytest.raises(NodeContractError, match="owner"):
        _run(http, {"name": "n", "owner": {"kind": "user"}})
    assert http.calls == []


def test_reuse_returns_the_collection_of_that_name_under_that_parent(http):
    http.will(
        "GET",
        "/collections",
        _Response(
            200,
            {
                "items": [
                    {"id": "other", "name": "Reel", "parentId": "elsewhere"},
                    {"id": "hit", "name": "Reel", "parentId": "p1"},
                ],
                "pagination": {},
            },
        ),
    )
    out = _run(http, {"name": "Reel", "parentId": "p1", "onExisting": "reuse"})
    assert out["collection_id"] == "hit" and out["created"] is False
    assert all(c[0] == "GET" for c in http.calls)


def test_reuse_creates_when_nothing_matches(http):
    http.will("GET", "/collections", _Response(200, {"items": [], "pagination": {}}))
    http.will("POST", "/collections", _Response(201, {**COLLECTION, "id": "made"}))
    out = _run(http, {"name": "Reel", "onExisting": "reuse"})
    assert out["collection_id"] == "made" and out["created"] is True
    assert http.calls[0][2]["params"]["rootOnly"] == "true"


def test_the_node_does_not_retry_because_a_create_is_not_idempotent():
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    assert manifest["max_retries"] == 0
