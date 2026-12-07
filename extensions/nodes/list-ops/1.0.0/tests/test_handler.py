"""List Operations handler: where the list comes from, what it refuses, the output contract."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "list-ops"
    instance_id: str = "n_list"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _run_with(config: dict[str, Any], data: dict[str, Any] | None = None):
    return _run(FakeCtx(config=config), NodeInput(data=data or {}))


DATA = {"items": [{"n": 3}, {"n": 1}, {"n": 2}], "result": {"labels": ["b", "a", "b"]}}


def test_default_items_path() -> None:
    out = _run_with({"operation": "sort", "sortKey": "n"}, DATA)
    assert out.data == {"items": [{"n": 1}, {"n": 2}, {"n": 3}], "items_uri": None, "count": 3}
    assert_output_matches_manifest(out.data, _MANIFEST, handle="items", label="sorted")


def test_items_path() -> None:
    out = _run_with({"operation": "dedupe", "itemsPath": "result.labels"}, DATA)
    assert out.data == {"items": ["b", "a"], "items_uri": None, "count": 2}


def test_items_reference_wins() -> None:
    out = _run_with({"operation": "limit", "count": 1, "items": ["x", "y"]}, DATA)
    assert out.data["items"] == ["x"]


def test_empty_result_is_fine() -> None:
    cfg = {"operation": "filter", "conditions": [{"field": "n", "operator": "gt", "value": 9}]}
    assert _run_with(cfg, DATA).data == {"items": [], "items_uri": None, "count": 0}


@pytest.mark.parametrize(
    ("config", "data", "match"),
    [
        ({"operation": "sort", "itemsPath": "nope"}, DATA, "missing, not a list"),
        ({"operation": "sort", "itemsPath": "result"}, DATA, "dict, not a list"),
        ({"operation": "sort", "items": "{{nodes.x.output.items}}"}, DATA, "did not resolve"),
        ({"operation": "explode"}, DATA, "unknown operation"),
        ({"operation": "filter", "conditions": []}, DATA, r"list-ops \(filter\)"),
    ],
)
def test_refusals(config, data, match) -> None:
    with pytest.raises(NodeContractError, match=match):
        _run_with(config, data)


def test_size_limits(monkeypatch) -> None:
    monkeypatch.setattr(h, "MAX_INPUT_ITEMS", 2)
    with pytest.raises(NodeContractError, match="limit is 2"):
        _run_with({"operation": "sort"}, DATA)
    monkeypatch.setattr(h, "MAX_INPUT_ITEMS", 100)
    monkeypatch.setattr(h, "MAX_RESULT_BYTES", 5)
    with pytest.raises(NodeContractError, match="limit is 5"):
        _run_with({"operation": "sort"}, DATA)


def test_every_operation_option_is_implemented() -> None:
    options = next(p for p in _MANIFEST["parameters"] if p["name"] == "operation")["options"]
    assert {o["value"] for o in options} == set(h.ops.OPERATIONS)


# ---------------------------------------------------------------------------
# 1.1.0: lists by S3 reference
# ---------------------------------------------------------------------------


class FakeS3:
    PREFIX = "s3://bucket/executions/t/p/e/"

    def __init__(self, objects: dict[str, Any] | None = None) -> None:
        self.objects = dict(objects or {})

    def get_run_json(self, uri: str, *, max_bytes: int) -> Any:
        if not uri.startswith(self.PREFIX):
            raise h.NodeContractError("outside this run")  # stands in for PrefixViolationError
        return self.objects[uri]

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"{self.PREFIX}nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: Any) -> None:
        self.objects[uri] = data


def _run_s3(config: dict[str, Any], s3: FakeS3):
    ctx = FakeCtx(config=config)
    ctx.s3 = s3
    ctx.instance_id = "n_ops"
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


def test_items_uri_reads_a_wrapped_or_bare_list() -> None:
    uri = FakeS3.PREFIX + "nodes/n_http/artifacts/items.json"
    s3 = FakeS3({uri: {"items": [3, 1, 2], "count": 3}})
    out = _run_s3({"operation": "sort", "itemsUri": uri}, s3)
    assert out.data["items"] == [1, 2, 3]
    s3.objects[uri] = [5, 4]
    assert _run_s3({"operation": "sort", "itemsUri": uri}, s3).data["items"] == [4, 5]


def test_items_uri_wins_over_items_path() -> None:
    uri = FakeS3.PREFIX + "x.json"
    out = _run_s3(
        {"operation": "limit", "count": 1, "itemsUri": uri, "itemsPath": "nope"},
        FakeS3({uri: [9, 8]}),
    )
    assert out.data["items"] == [9]


def test_an_unresolved_items_uri_is_named() -> None:
    with pytest.raises(NodeContractError, match="did not resolve to an s3:// URI"):
        _run_s3({"operation": "sort", "itemsUri": "{{nodes.x.output.items_uri}}"}, FakeS3())


def test_a_large_result_goes_to_s3_only() -> None:
    uri = FakeS3.PREFIX + "big.json"
    rows = [{"i": i, "pad": "x" * 100} for i in range(3000)]  # ~400 KB
    s3 = FakeS3({uri: rows})
    out = _run_s3({"operation": "sort", "itemsUri": uri, "sortKey": "i", "descending": True}, s3)
    assert out.data["items"] is None and out.data["count"] == 3000
    stored = s3.objects[out.data["items_uri"]]
    assert stored["count"] == 3000 and stored["items"][0]["i"] == 2999
