"""remove-entity-relationship 1.0.0: both ways to name links, the cap, and a second run."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceDeniedError  # noqa: E402
from medialake_node_core.tenant_settings import PipelineLimits  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example.com/v1"
ENT = f"{BASE}/entities"


class _Response:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Http:
    """Links as ``{rid: row}``; each row has relationshipType, sourceId, targetId."""

    def __init__(self, links: dict[str, dict[str, Any]] | None = None, entities=("e1",)) -> None:
        self.links = links or {}
        self.entities = set(entities)
        self.forced: dict[str, _Response] = {}
        self.calls: list[tuple[str, str, Any]] = []

    def deletes(self) -> list[str]:
        return [c[1] for c in self.calls if c[0] == "DELETE"]

    def get(self, url: str, params: Any = None, **_: Any) -> _Response:
        self.calls.append(("GET", url, params))
        entity_id = url.removeprefix(f"{ENT}/").removesuffix("/relationships")
        if entity_id not in self.entities:
            return _Response(404, {"error": {"code": "NOT_FOUND", "message": "gone"}})
        rows = [
            {"relationshipId": rid, **row}
            for rid, row in self.links.items()
            if row["relationshipType"] == params.get("relationshipType")
            and params.get("counterpartId") in (row["sourceId"], row["targetId"])
        ]
        return _Response(200, {"data": {"items": rows, "pagination": {"nextCursor": None}}})

    def delete(self, url: str, **_: Any) -> _Response:
        self.calls.append(("DELETE", url, None))
        entity_id, _, rid = url.removeprefix(f"{ENT}/").partition("/relationships/")
        if rid in self.forced:
            return self.forced[rid]
        row = self.links.get(rid)
        if row is None or entity_id not in (row["sourceId"], row["targetId"]):
            return _Response(404, {"error": {"code": "NOT_FOUND", "message": "gone"}})
        del self.links[rid]
        return _Response(204)


def _link(kind: str, src: str, dst: str, **extra: Any) -> dict[str, Any]:
    return {"relationshipType": kind, "sourceId": src, "targetId": dst, **extra}


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _ctx(http, subjects=None, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_unlink",
        correlation_id="c1",
        node_id="remove-entity-relationship",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-remove-entity-relationship"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.http = http
    ctx.subject_inputs = list(subjects or [])
    return ctx


def _run(ctx, limit: int = 100):
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        return h.handler.__wrapped__(ctx, NodeInput(data={}))


def _codes(out, bucket: str) -> dict[str, str]:
    return {e["relationship_id"]: e["code"] for e in out.data[bucket]}


def test_ids_are_deleted_and_a_missing_edge_is_unchanged():
    http = _Http({"r1": _link("knows", "e1", "e2")})
    out = _run(_ctx(http, entity_id="e1", relationship_ids=["r1", "r2"]))
    assert _codes(out, "changed") == {"r1": "CHANGED"}
    assert _codes(out, "unchanged") == {"r2": "UNCHANGED"}
    assert out.data["relationship_ids"] == ["r1", "r2"]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")


def test_a_second_run_removes_nothing():
    http = _Http({"r1": _link("knows", "e1", "e2")})
    _run(_ctx(http, entity_id="e1", relationship_ids=["r1"]))
    out = _run(_ctx(http, entity_id="e1", relationship_ids=["r1"]))
    assert out.data["changed"] == [] and _codes(out, "unchanged") == {"r1": "UNCHANGED"}


def test_type_and_target_removes_every_match_and_only_those():
    http = _Http(
        {
            "r1": _link("has-participant", "e1", "e2"),
            "r2": _link("has-participant", "e1", "e2"),
            "r3": _link("has-participant", "e1", "e3"),
            "r4": _link("knows", "e1", "e2"),
        }
    )
    out = _run(_ctx(http, entity_id="e1", type="has-participant", target_entity_id="e2"))
    assert _codes(out, "changed") == {"r1": "CHANGED", "r2": "CHANGED"}
    assert set(http.links) == {"r3", "r4"}


def test_type_and_target_with_no_match_is_unchanged():
    http = _Http({"r4": _link("knows", "e1", "e2")})
    out = _run(_ctx(http, entity_id="e1", type="has-participant", target_entity_id="e2"))
    assert out.data["unchanged_count"] == 1 and out.data["changed"] == []
    assert http.deletes() == []
    assert out.data["relationship_ids"] == []


def test_a_link_listed_from_a_merged_entity_is_deleted_through_it():
    http = _Http({"r1": _link("knows", "old", "e2")}, entities=("e1", "old"))
    out = _run(_ctx(http, entity_id="e1", type="knows", target_entity_id="e2"))
    assert http.deletes() == [f"{ENT}/old/relationships/r1"]
    assert _codes(out, "changed") == {"r1": "CHANGED"}


def test_a_link_to_an_asset_is_deleted_through_the_entity():
    http = _Http({"r1": _link("appears-in", "a1", "e1", sourceType="asset")})
    _run(_ctx(http, entity_id="e1", type="appears-in", target_entity_id="a1"))
    assert http.deletes() == [f"{ENT}/e1/relationships/r1"]


def test_a_missing_entity_in_type_mode_is_refused():
    out = _run(_ctx(_Http(entities=()), entity_id="e1", type="knows", target_entity_id="e2"))
    assert out.data["refused"][0]["code"] == "NOT_FOUND"


def test_over_the_cap_fails_before_any_delete():
    http = _Http({f"r{i}": _link("knows", "e1", "e2") for i in range(3)})
    with pytest.raises(NodePermanentError, match="more than 2"):
        _run(_ctx(http, entity_id="e1", type="knows", target_entity_id="e2", max_items=2))
    with pytest.raises(NodePermanentError, match="over the limit of 2"):
        _run(_ctx(http, entity_id="e1", relationship_ids=["r0", "r1", "r2"]), limit=2)
    assert http.deletes() == []


def test_both_ways_or_neither_is_a_setup_error():
    http = _Http()
    with pytest.raises(NodePermanentError, match="not both"):
        _run(_ctx(http, entity_id="e1", relationship_ids=["r1"], type="knows"))
    with pytest.raises(NodePermanentError, match="Name what to remove"):
        _run(_ctx(http, entity_id="e1", type="knows"))
    assert http.calls == []


def test_dry_run_deletes_nothing():
    http = _Http({"r1": _link("knows", "e1", "e2")})
    out = _run(_ctx(http, entity_id="e1", type="knows", target_entity_id="e2", dry_run=True))
    assert _codes(out, "changed") == {"r1": "WOULD_CHANGE"}
    assert http.deletes() == [] and "r1" in http.links


def test_a_refusal_is_reported_and_a_denial_fails():
    http = _Http({"r1": _link("knows", "e1", "e2"), "r2": _link("knows", "e1", "e2")})
    http.forced["r1"] = _Response(409, {"error": {"code": "ENTITY_MERGED", "message": "m"}})
    out = _run(_ctx(http, entity_id="e1", relationship_ids=["r1", "r2"]))
    assert _codes(out, "refused") == {"r1": "ENTITY_MERGED"}
    assert _codes(out, "changed") == {"r2": "CHANGED"}
    with pytest.raises(NodePermanentError, match="refused"):
        http.links["r2"] = _link("knows", "e1", "e2")
        _run(_ctx(http, entity_id="e1", relationship_ids=["r1", "r2"], fail_on_refused=True))
    http.forced["r2"] = _Response(403, {"error": {"code": "FORBIDDEN", "message": "no"}})
    with pytest.raises(ServiceDeniedError):
        _run(_ctx(http, entity_id="e1", relationship_ids=["r2"]))


def test_the_entity_comes_from_the_run_subject_when_unset():
    http = _Http({"r1": _link("knows", "e1", "e2")})
    out = _run(_ctx(http, [{"kind": "entity", "entityId": "e1"}], relationship_ids=["r1"]))
    assert out.data["entity_id"] == "e1" and _codes(out, "changed") == {"r1": "CHANGED"}
    with pytest.raises(NodePermanentError, match="no entity subject"):
        _run(_ctx(http, relationship_ids=["r1"]))


def test_an_empty_id_list_fails_unless_fail_when_empty_is_off():
    http = _Http()
    with pytest.raises(NodePermanentError, match="Nothing to remove"):
        _run(_ctx(http, entity_id="e1", relationship_ids=[]))
    out = _run(_ctx(http, entity_id="e1", relationship_ids=[], fail_when_empty=False))
    assert out.data["changed_count"] == 0 and http.deletes() == []
