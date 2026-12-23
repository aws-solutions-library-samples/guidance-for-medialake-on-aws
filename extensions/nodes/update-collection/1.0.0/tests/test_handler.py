"""update-collection 1.0.0: the handler over a fake Collections API."""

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
        node_id="update-collection",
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


def _current(http, version=3, metadata=None):
    http.will(
        "GET",
        "/collections/c1",
        _Response(
            200, {**COLLECTION, "version": version, "metadata": metadata or {"a": 1, "b": 2}}
        ),
    )


def test_merges_metadata_at_the_version_read(http):
    _current(http)
    http.will(
        "PATCH",
        "/collections/c1",
        _Response(200, {**COLLECTION, "version": 4, "metadata": {"a": 1, "b": 2, "c": 3}}),
    )
    out = _run(http, {"collectionId": "c1", "metadata": {"c": 3}})
    assert http.calls[1][2]["json"] == {"expectedVersion": 3, "metadata": {"a": 1, "b": 2, "c": 3}}
    assert out["version"] == 4
    assert_output_matches_manifest(out, _MANIFEST, label="update")


def test_replace_and_removal(http):
    _current(http)
    http.will("PATCH", "/collections/c1", _Response(200, COLLECTION))
    _run(
        http,
        {
            "collectionId": "c1",
            "metadata": {"x": 1, "y": 2},
            "metadataMode": "replace",
            "removeMetadataKeys": ["y"],
        },
    )
    assert http.calls[1][2]["json"]["metadata"] == {"x": 1}


def test_removal_may_be_a_comma_list(http):
    _current(http)
    http.will("PATCH", "/collections/c1", _Response(200, COLLECTION))
    _run(http, {"collectionId": "c1", "removeMetadataKeys": "a, b"})
    assert http.calls[1][2]["json"]["metadata"] == {}


def test_name_only_leaves_metadata_alone(http):
    _current(http)
    http.will("PATCH", "/collections/c1", _Response(200, COLLECTION))
    _run(http, {"collectionId": "c1", "name": "New"})
    assert http.calls[1][2]["json"] == {"expectedVersion": 3, "name": "New"}


def test_an_update_that_changes_nothing_is_refused(http):
    with pytest.raises(NodeContractError, match="Nothing to update"):
        _run(http, {"collectionId": "c1"})
    assert http.calls == []


def test_metadata_that_is_not_an_object_is_refused(http):
    with pytest.raises(NodeContractError, match="JSON object"):
        _run(http, {"collectionId": "c1", "metadata": [1]})


def test_a_fixed_version_that_moved_on_fails_without_following(http):
    _current(http, version=4)
    http.will(
        "PATCH",
        "/collections/c1",
        _Response(409, error={"code": "VERSION_CONFLICT", "message": "m"}),
    )
    from medialake_node_core.errors import NodeTransientError

    with pytest.raises(NodeTransientError):
        _run(http, {"collectionId": "c1", "name": "n", "expectedVersion": 3})
    assert http.calls[1][2]["json"]["expectedVersion"] == 3
