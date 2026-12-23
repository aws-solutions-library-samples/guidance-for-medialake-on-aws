"""remove-asset-relationship 1.0.0: pre-list, ambiguity, producer guard, dry run and the cap."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceFailedError,
    ServiceRefusedError,
)
from medialake_node_core.tenant_settings import PipelineLimits  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _edge(rid, source, target, type_="related_to", producer=None):
    row = {
        "relationshipId": rid,
        "sourceAssetId": source,
        "targetAssetId": target,
        "type": type_,
        "metadata": {},
    }
    if producer:
        row["producer"] = producer
    return row


class FakeService:
    def __init__(self, edges, missing=()):
        self.edges = list(edges)
        self.missing = set(missing)  # source assets the service does not know
        self.calls: list[tuple] = []
        self.gone_on_delete: set[str] = set()  # edge ids another writer removes after the list
        self.delete_refuses: dict[str, ServiceRefusedError] = {}

    def writes(self):
        return [c for c in self.calls if c[0] == "remove_relationship"]

    def list_relationships(self, asset_id, *, relationship_type=None):
        self.calls.append(("list_relationships", asset_id, relationship_type))
        if asset_id in self.missing:
            raise ServiceRefusedError("nf", status_code=404, code="NOT_FOUND", details={})
        return [
            dict(e)
            for e in self.edges
            if e["sourceAssetId"] == asset_id
            and (relationship_type is None or e["type"] == relationship_type)
        ]

    def remove_relationship(
        self, asset_id, target_asset_id, *, relationship_type, relationship_id=None
    ):
        self.calls.append(
            ("remove_relationship", asset_id, target_asset_id, relationship_type, relationship_id)
        )
        if relationship_id in self.delete_refuses:
            raise self.delete_refuses[relationship_id]
        if relationship_id in self.gone_on_delete:
            return None
        hit = [e for e in self.edges if e["relationshipId"] == relationship_id]
        if not hit:
            return None
        self.edges.remove(hit[0])
        return {
            "sourceAssetId": asset_id,
            "targetAssetId": target_asset_id,
            "type": relationship_type,
            "relationshipId": relationship_id,
        }


def _run(service, data=None, limit=100, **config):
    config.setdefault("type", "related_to")
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_rel",
        correlation_id="c1",
        node_id="remove-asset-relationship",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-remove-asset-relationship"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = service
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")
    return out.data


# ---------------------------------------------------------------------------
# The plain case
# ---------------------------------------------------------------------------


def test_removes_one_edge_after_listing_and_sends_its_id():
    svc = FakeService([_edge("r1", "a1", "b1")])
    out = _run(svc, items=["a1"], target_asset_id="b1")
    assert out["changed_count"] == 1
    entry = out["changed"][0]
    assert (entry["asset_id"], entry["target_asset_id"], entry["relationship_id"]) == (
        "a1",
        "b1",
        "r1",
    )
    assert entry["type"] == "related_to" and entry["producer"] == ""
    assert [c[0] for c in svc.calls] == ["list_relationships", "remove_relationship"]
    assert svc.calls[0][2] == "related_to"  # the list is filtered by type
    assert svc.writes() == [("remove_relationship", "a1", "b1", "related_to", "r1")]
    assert svc.edges == []
    assert out["items"] == [{"asset_id": "a1"}]


def test_a_list_of_targets_and_a_list_listed_once_per_source():
    svc = FakeService([_edge("r1", "a1", "b1"), _edge("r2", "a1", "b2")])
    out = _run(svc, items=["a1"], target_asset_id=["b1", "b2"])
    assert out["changed_count"] == 2
    assert [c[0] for c in svc.calls].count("list_relationships") == 1


def test_other_types_and_other_targets_are_left_alone():
    svc = FakeService(
        [_edge("r1", "a1", "b1"), _edge("r2", "a1", "b1", "derived_from"), _edge("r3", "a1", "b2")]
    )
    _run(svc, items=["a1"], target_asset_id="b1")
    assert sorted(e["relationshipId"] for e in svc.edges) == ["r2", "r3"]


# ---------------------------------------------------------------------------
# Missing and ambiguous
# ---------------------------------------------------------------------------


def test_a_missing_edge_is_unchanged_with_no_delete():
    svc = FakeService([])
    out = _run(svc, items=["a1"], target_asset_id="b1")
    assert out["unchanged_count"] == 1 and out["unchanged"][0]["code"] == "NO_SUCH_EDGE"
    assert svc.writes() == []


def test_an_edge_gone_between_list_and_delete_is_unchanged():
    svc = FakeService([_edge("r1", "a1", "b1")])
    svc.gone_on_delete.add("r1")
    out = _run(svc, items=["a1"], target_asset_id="b1")
    assert out["unchanged_count"] == 1 and out["changed_count"] == 0


def test_several_edges_with_no_id_are_refused_ambiguous_with_the_candidates():
    svc = FakeService([_edge("r2", "a1", "b1"), _edge("r1", "a1", "b1")])
    out = _run(svc, items=["a1"], target_asset_id="b1")
    (entry,) = out["refused"]
    assert entry["code"] == "AMBIGUOUS" and entry["candidates"] == ["r1", "r2"]
    assert svc.writes() == [] and len(svc.edges) == 2


def test_relationship_id_picks_one_of_several():
    svc = FakeService([_edge("r1", "a1", "b1"), _edge("r2", "a1", "b1")])
    out = _run(svc, items=["a1"], target_asset_id="b1", relationship_id="r2")
    assert out["changed_count"] == 1 and [e["relationshipId"] for e in svc.edges] == ["r1"]


def test_a_relationship_id_that_matches_nothing_is_unchanged():
    svc = FakeService([_edge("r1", "a1", "b1")])
    out = _run(svc, items=["a1"], target_asset_id="b1", relationship_id="zzz")
    assert out["unchanged_count"] == 1 and svc.writes() == []


# ---------------------------------------------------------------------------
# Producer-owned edges
# ---------------------------------------------------------------------------


def test_a_producer_owned_edge_is_refused_and_names_the_producer():
    svc = FakeService([_edge("r1", "a1", "b1", producer="edl:e9")])
    out = _run(svc, items=["a1"], target_asset_id="b1")
    (entry,) = out["refused"]
    assert entry["code"] == "PRODUCER_OWNED" and entry["producer"] == "edl:e9"
    assert svc.writes() == [] and len(svc.edges) == 1


def test_allow_producer_owned_removes_it_and_still_names_the_producer():
    svc = FakeService([_edge("r1", "a1", "b1", producer="edl:e9")])
    out = _run(svc, items=["a1"], target_asset_id="b1", allow_producer_owned=True)
    assert out["changed"][0]["producer"] == "edl:e9" and svc.edges == []


def test_a_hand_made_edge_has_an_empty_producer():
    svc = FakeService([_edge("r1", "a1", "b1")])
    assert _run(svc, items=["a1"], target_asset_id="b1")["changed"][0]["producer"] == ""


def test_allow_producer_owned_is_read_as_a_strict_boolean():
    svc = FakeService([_edge("r1", "a1", "b1", producer="edl:e9")])
    with pytest.raises(NodePermanentError):
        _run(svc, items=["a1"], target_asset_id="b1", allow_producer_owned="maybe")
    assert svc.calls == []


# ---------------------------------------------------------------------------
# dry_run
# ---------------------------------------------------------------------------


def test_dry_run_lists_and_reports_but_deletes_nothing():
    svc = FakeService(
        [
            _edge("r1", "a1", "b1"),
            _edge("r2", "a1", "b2", producer="edl:e9"),
            _edge("r3", "a1", "b3"),
            _edge("r4", "a1", "b3"),
        ]
    )
    out = _run(svc, items=["a1"], target_asset_id=["b1", "b2", "b3", "b4"], dry_run=True)
    assert out["dry_run"] is True
    assert out["changed"][0]["code"] == "WOULD_CHANGE"
    assert [e["code"] for e in out["refused"]] == ["PRODUCER_OWNED", "AMBIGUOUS"]
    assert out["unchanged"][0]["target_asset_id"] == "b4"
    assert svc.writes() == [] and len(svc.edges) == 4


# ---------------------------------------------------------------------------
# Refusals from the service
# ---------------------------------------------------------------------------


def test_a_missing_source_asset_is_refused_and_others_still_run():
    svc = FakeService([_edge("r1", "a2", "b1")], missing={"ghost"})
    out = _run(svc, items=["ghost", "a2"], target_asset_id="b1")
    assert out["refused"][0]["asset_id"] == "ghost" and out["refused"][0]["code"] == "NOT_FOUND"
    assert out["changed_count"] == 1


def test_a_service_refusal_on_delete_is_refused_with_its_code():
    svc = FakeService([_edge("r1", "a1", "b1")])
    svc.delete_refuses["r1"] = ServiceRefusedError(
        "no", status_code=409, code="INVALID_STATE", details={"state": "trashed"}
    )
    out = _run(svc, items=["a1"], target_asset_id="b1")
    assert out["refused"][0]["code"] == "INVALID_STATE" and out["refused"][0]["reason"] == "trashed"


def test_fail_on_refused_fails_after_every_edge_was_tried():
    svc = FakeService([_edge("r1", "a1", "b1", producer="edl:e9"), _edge("r2", "a2", "b1")])
    with pytest.raises(NodePermanentError, match="1 of 2 edges were refused"):
        _run(svc, items=["a1", "a2"], target_asset_id="b1", fail_on_refused=True)
    assert [e["relationshipId"] for e in svc.edges] == ["r1"]


def test_a_server_error_propagates():
    svc = FakeService([])
    with patch.object(
        svc,
        "list_relationships",
        side_effect=ServiceFailedError("x", status_code=503, code="E", details={}),
    ):
        with pytest.raises(ServiceFailedError):
            _run(svc, items=["a1"], target_asset_id="b1")


# ---------------------------------------------------------------------------
# Setup, empty and the cap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("type_", [None, "", "  "])
def test_type_is_required_before_any_call(type_):
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="type"):
        _run(svc, items=["a1"], target_asset_id="b1", type=type_)
    assert svc.calls == []


@pytest.mark.parametrize("target", [None, "", [], [""], 5])
def test_a_target_is_required_before_any_call(target):
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="target_asset_id"):
        _run(svc, items=["a1"], target_asset_id=target)
    assert svc.calls == []


def test_a_relationship_id_with_several_targets_fails_before_any_call():
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="relationship_id"):
        _run(svc, items=["a1"], target_asset_id=["b1", "b2"], relationship_id="r1")
    assert svc.calls == []


def test_over_the_cap_fails_with_no_call_and_counts_source_target_pairs():
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="4 edges is over the limit of 3"):
        _run(svc, items=["a1", "a2"], target_asset_id=["b1", "b2"], limit=3)
    assert svc.calls == []


def test_max_items_lowers_the_cap_and_cannot_raise_it():
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="limit of 1"):
        _run(svc, items=["a1", "a2"], target_asset_id="b1", max_items=1)
    with pytest.raises(NodePermanentError, match="limit of 1"):
        _run(svc, items=["a1", "a2"], target_asset_id="b1", limit=1, max_items=50)
    assert svc.calls == []


def test_the_tenant_limit_read_failing_fails_the_step_with_no_call():
    svc = FakeService([])
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p",
        execution_id="e",
        instance_id="n",
        correlation_id="c",
        node_id="remove-asset-relationship",
        version="1.0.0",
        node_run_id="nr",
        config={"items": ["a1"], "type": "related_to", "target_asset_id": "b1"},
        logger=logging.getLogger("t"),
        data_bucket="d",
        execution_prefix="x/",
    )
    ctx.assets = svc
    err = ServiceFailedError("down", status_code=503, code="HTTP_503", details={})
    with patch.object(h, "read_pipeline_limits", side_effect=err):
        with pytest.raises(ServiceFailedError):
            h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert svc.calls == []


def test_an_empty_items_list_fails_unless_fail_when_empty_is_off():
    svc = FakeService([])
    with pytest.raises(NodePermanentError, match="Nothing to act on"):
        _run(svc, items=[], target_asset_id="b1")
    out = _run(svc, items=[], target_asset_id="b1", fail_when_empty=False)
    assert out["changed_count"] == 0 and out["items"] == [] and svc.calls == []
