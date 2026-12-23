"""get-entity 1.0.0: what is asked of the entity routes, and how each answer is reported."""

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
INCLUDED = (
    "entities[].metadata",
    "entities[].relationships",
    "entities[].relationships_complete",
    "entities[].key_art",
)
NO_MISSING = ("missing[].entity_id", "missing[].result")


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


def _summary(entity_id: str, result: str = "found", **extra: Any) -> dict[str, Any]:
    if result != "found":
        return {"entityId": entity_id, "result": result}
    return {
        "entityId": entity_id,
        "result": "found",
        "entityTypeId": "person",
        "name": f"Name {entity_id}",
        "status": "active",
        "lifecycleState": "ACTIVE",
        "mergedInto": None,
        "trashed": False,
        "thumbnail": None,
        "thumbnailAssetType": None,
        **extra,
    }


class _Http:
    """Answers the entity routes from an in-memory store; records every call."""

    def __init__(self, summaries=None, *, batch_status=200, pages=None, detail=None, art=None):
        self.summaries = summaries or {}
        self.batch_status = batch_status
        self.pages = pages or {}
        self.detail = detail or {}
        self.art = art or {}
        self.calls: list[tuple[str, str, Any]] = []

    def post(self, url: str, json: Any = None, **_: Any) -> _Response:
        self.calls.append(("POST", url, json))
        assert url == f"{BASE}/entities/batch-get"
        if self.batch_status != 200:
            return _Response(self.batch_status, {"error": {"code": "BOOM", "message": "no"}})
        results = [self.summaries.get(i) or _summary(i, "not_found") for i in json["entityIds"]]
        return _Response(200, {"data": {"results": results}})

    def get(self, url: str, params: Any = None, **_: Any) -> _Response:
        self.calls.append(("GET", url, params))
        path = url.removeprefix(f"{BASE}/entities/")
        entity_id, _, sub = path.partition("/")
        if sub == "":
            return _Response(200, {"data": {"entityId": entity_id, **self.detail[entity_id]}})
        if sub == "key-art":
            return _Response(200, {"data": {"entityId": entity_id, "slots": self.art[entity_id]}})
        if sub == "relationships":
            pages = self.pages[entity_id]
            index = int((params or {}).get("cursor") or 0)
            nxt = str(index + 1) if index + 1 < len(pages) else None
            return _Response(
                200, {"data": {"items": pages[index], "pagination": {"nextCursor": nxt}}}
            )
        raise AssertionError(f"unexpected GET {url}")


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
        instance_id="n_entity",
        correlation_id="c1",
        node_id="get-entity",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-get-entity"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.http = http
    ctx.subject_inputs = list(subjects or [])
    return ctx


def _run(ctx, data=None):
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


def test_one_id_is_read_with_one_batch_call():
    http = _Http({"e1": _summary("e1")})
    out = _run(_ctx(http, entity_ids=["e1"]))
    assert http.calls == [("POST", f"{BASE}/entities/batch-get", {"entityIds": ["e1"]})]
    assert out.routing_key == "entity"
    assert out.data["count"] == 1 and out.data["missing"] == []
    entity = out.data["entities"][0]
    assert entity["entity_id"] == "e1" and entity["name"] == "Name e1"
    assert entity["entity_type_id"] == "person" and entity["trashed"] is False
    assert_output_matches_manifest(
        out.data, _MANIFEST, handle="entity", absent_ok=(*INCLUDED, *NO_MISSING)
    )


def test_a_hundred_ids_go_in_one_call_and_keep_their_order():
    ids = [f"e{i}" for i in range(100)]
    http = _Http({i: _summary(i) for i in ids})
    out = _run(_ctx(http, entity_ids=ids))
    assert len(http.calls) == 1 and http.calls[0][2] == {"entityIds": ids}
    assert [e["entity_id"] for e in out.data["entities"]] == ids


def test_a_hundred_and_one_ids_fail_before_any_call():
    http = _Http()
    with pytest.raises(NodePermanentError, match="At most 100"):
        _run(_ctx(http, entity_ids=[f"e{i}" for i in range(101)]))
    assert http.calls == []


def test_duplicates_and_a_comma_string_are_accepted():
    http = _Http({"e1": _summary("e1"), "e2": _summary("e2")})
    _run(_ctx(http, entity_ids="e1, e2,e1"))
    assert http.calls[0][2] == {"entityIds": ["e1", "e2"]}


def test_a_missing_id_is_listed_and_the_found_ones_go_on():
    http = _Http({"e1": _summary("e1")})
    out = _run(_ctx(http, entity_ids=["e1", "gone"]))
    assert out.routing_key == "entity"
    assert out.data["missing"] == [{"entity_id": "gone", "result": "not_found"}]
    assert out.data["missing_count"] == 1
    assert_output_matches_manifest(out.data, _MANIFEST, handle="entity", absent_ok=INCLUDED)


def test_only_missing_ids_route_to_not_found():
    out = _run(_ctx(_Http(), entity_ids=["gone"]))
    assert out.routing_key == "not_found"
    assert out.data["entities"] == [] and out.data["count"] == 0
    assert_output_matches_manifest(out.data, _MANIFEST, handle="not_found")


def test_fail_when_missing_fails_the_step_with_every_missing_id():
    http = _Http({"e1": _summary("e1"), "hidden": _summary("hidden", "no_access")})
    with pytest.raises(NodePermanentError, match=r"gone \(not_found\), hidden \(no_access\)"):
        _run(_ctx(http, entity_ids=["e1", "gone", "hidden"], fail_when_missing=True))


def test_a_merged_entity_is_returned_as_held_and_not_followed():
    http = _Http({"old": _summary("old", lifecycleState="MERGED", mergedInto="new")})
    out = _run(_ctx(http, entity_ids=["old"]))
    (entity,) = out.data["entities"]
    assert entity["entity_id"] == "old"
    assert entity["lifecycle_state"] == "MERGED" and entity["merged_into"] == "new"
    assert [c[1] for c in http.calls] == [f"{BASE}/entities/batch-get"]


def test_a_trashed_entity_is_flagged_or_listed_as_the_service_answers():
    http = _Http(
        {
            "binned": _summary("binned", status="deleted", trashed=True),
            "hidden": _summary("hidden", "no_access"),
        }
    )
    out = _run(_ctx(http, entity_ids=["binned", "hidden"]))
    assert out.data["entities"][0]["trashed"] is True
    assert out.data["entities"][0]["status"] == "deleted"
    assert out.data["missing"] == [{"entity_id": "hidden", "result": "no_access"}]


def test_include_metadata_reads_the_detail_route():
    http = _Http({"e1": _summary("e1")}, detail={"e1": {"metadata": {"bio": {"born": 1970}}}})
    out = _run(_ctx(http, entity_ids=["e1"], include=["metadata"]))
    assert ("GET", f"{BASE}/entities/e1", None) in http.calls
    assert out.data["entities"][0]["metadata"] == {"bio": {"born": 1970}}
    assert "relationships" not in out.data["entities"][0]


def test_include_relationships_follows_every_page():
    pages = {"e1": [[{"relationshipId": "r1"}], [{"relationshipId": "r2"}]]}
    http = _Http({"e1": _summary("e1")}, pages=pages)
    out = _run(_ctx(http, entity_ids=["e1"], include=["relationships"]))
    entity = out.data["entities"][0]
    assert [r["relationshipId"] for r in entity["relationships"]] == ["r1", "r2"]
    assert entity["relationships_complete"] is True
    gets = [c for c in http.calls if c[0] == "GET"]
    assert gets[0] == ("GET", f"{BASE}/entities/e1/relationships", {"pageSize": 500})
    assert gets[1][2] == {"pageSize": 500, "cursor": "1"}


def test_relationships_past_the_page_cap_are_marked_incomplete():
    pages = {"e1": [[{"relationshipId": f"r{i}"}] for i in range(h.MAX_RELATIONSHIP_PAGES + 1)]}
    http = _Http({"e1": _summary("e1")}, pages=pages)
    out = _run(_ctx(http, entity_ids=["e1"], include=["relationships"]))
    entity = out.data["entities"][0]
    assert len(entity["relationships"]) == h.MAX_RELATIONSHIP_PAGES
    assert entity["relationships_complete"] is False


def test_include_key_art_reads_the_slots():
    slots = {"poster": {"assetId": "a1", "attribution": "Studio"}}
    http = _Http({"e1": _summary("e1")}, art={"e1": slots})
    out = _run(_ctx(http, entity_ids=["e1"], include=["key_art"]))
    assert out.data["entities"][0]["key_art"] == slots


def test_every_include_together_matches_the_manifest_and_skips_missing_ids():
    http = _Http(
        {"e1": _summary("e1")},
        detail={"e1": {"metadata": {}}},
        pages={"e1": [[]]},
        art={"e1": {}},
    )
    out = _run(
        _ctx(http, entity_ids=["e1", "gone"], include=["metadata", "relationships", "key_art"])
    )
    assert not any("gone" in c[1] for c in http.calls if c[0] == "GET")
    assert_output_matches_manifest(out.data, _MANIFEST, handle="entity")


def test_an_unknown_include_value_is_refused():
    with pytest.raises(NodePermanentError, match="unknown values"):
        _run(_ctx(_Http(), entity_ids=["e1"], include=["faces"]))


def test_given_but_empty_ids_read_nothing_and_never_the_subject():
    http = _Http({"subj": _summary("subj")})
    subjects = [{"kind": "entity", "entityId": "subj"}]
    out = _run(_ctx(http, subjects=subjects, entity_ids=[]))
    assert http.calls == []
    assert out.data["entities"] == [] and out.routing_key == "not_found"


def test_unset_ids_read_the_run_entity_subject():
    http = _Http({"subj": _summary("subj")})
    subjects = [{"kind": "asset", "assetId": "a1"}, {"kind": "entity", "entityId": "subj"}]
    out = _run(_ctx(http, subjects=subjects))
    assert http.calls[0][2] == {"entityIds": ["subj"]}
    assert out.data["entities"][0]["entity_id"] == "subj"


def test_no_ids_and_no_entity_subject_fails():
    http = _Http()
    with pytest.raises(NodePermanentError, match="no entity subject"):
        _run(_ctx(http, subjects=[{"kind": "asset", "assetId": "a1"}]))
    assert http.calls == []


def test_service_answers_are_typed_errors():
    with pytest.raises(ServiceFailedError) as failed:
        _run(_ctx(_Http(batch_status=503), entity_ids=["e1"]))
    assert failed.value.status_code == 503
    with pytest.raises(ServiceRefusedError) as refused:
        _run(_ctx(_Http(batch_status=400), entity_ids=["e1"]))
    assert refused.value.code == "BOOM"
