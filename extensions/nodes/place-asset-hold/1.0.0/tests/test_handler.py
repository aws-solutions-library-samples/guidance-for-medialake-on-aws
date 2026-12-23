"""place-asset-hold 1.0.0: the guards, the stable hold id, the run link and a re-run.

The fake behaves like the asset service for the two calls the node makes. ``place_hold`` in
the real layer re-reads ``rev`` and retries once on a stale rev itself; the fake can raise a
``REVISION_CONFLICT`` that the layer let through, to show the node reports it and does not loop.
"""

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


def _refuse(status, code, **details):
    return ServiceRefusedError("refused", status_code=status, code=code, details=details)


class FakeService:
    def __init__(self, assets):
        self.assets = assets  # id -> {"rev": int, "holds": {hold_id: kind}, "state": str}
        self.calls: list[tuple] = []
        self.conflicts: dict[str, int] = {}  # asset id -> place_hold calls that answer 409

    def writes(self):
        return [c for c in self.calls if c[0] == "place_hold"]

    def list_holds(self, asset_id):
        self.calls.append(("list_holds", asset_id))
        if asset_id not in self.assets:
            raise _refuse(404, "NOT_FOUND")
        a = self.assets[asset_id]
        return {
            "assetId": asset_id,
            "rev": a["rev"],
            "holds": [{"holdId": i, "kind": k} for i, k in a["holds"].items()],
        }

    def place_hold(self, asset_id, *, hold_id, kind, reason, expected_rev, reference=None):
        self.calls.append(("place_hold", asset_id, hold_id, kind, reason, expected_rev, reference))
        a = self.assets[asset_id]
        if self.conflicts.get(asset_id, 0) > 0:
            self.conflicts[asset_id] -= 1
            raise _refuse(409, "REVISION_CONFLICT", assetId=asset_id)
        if a["state"] == "purging":
            raise _refuse(409, "INVALID_STATE", state="purging")
        if hold_id in a["holds"]:
            return {"assetId": asset_id, "changed": False}
        a["holds"][hold_id] = kind
        a["rev"] += 1
        return {"assetId": asset_id, "changed": True}


def _asset(rev=1, holds=None, state="active"):
    return {"rev": rev, "holds": dict(holds or {}), "state": state}


def _ctx(config, pipeline_id="p-1", execution_id="exec-1"):
    return NodeContext(
        tenant_id="t1",
        pipeline_id=pipeline_id,
        execution_id=execution_id,
        instance_id="n_hold",
        correlation_id="c1",
        node_id="place-asset-hold",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-place-asset-hold"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )


def _run(service, data=None, limit=100, ctx_args=None, **config):
    config.setdefault("kind", "retention")
    config.setdefault("reason", "legal review")
    ctx = _ctx(config, **(ctx_args or {}))
    ctx.assets = service
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")
    return out.data


def _ids(entries):
    return [e["asset_id"] for e in entries]


# ---------------------------------------------------------------------------
# The hold
# ---------------------------------------------------------------------------


def test_places_a_hold_with_the_read_rev_the_reason_and_the_run_link():
    svc = FakeService({"a1": _asset(rev=7)})
    out = _run(svc, items=["a1"], kind="investigation", reason="case 12")
    assert _ids(out["changed"]) == ["a1"] and out["changed_count"] == 1
    (call,) = svc.writes()
    _, asset_id, hold_id, kind, reason, rev, reference = call
    assert (asset_id, kind, reason, rev) == ("a1", "investigation", "case 12", 7)
    assert reference == "/workflows/executions?executionId=exec-1"
    assert out["reference"] == reference
    assert out["holds"] == [{"asset_id": "a1", "hold_id": hold_id, "kind": "investigation"}]
    assert out["items"] == [{"asset_id": "a1"}]
    assert svc.assets["a1"]["holds"] == {hold_id: "investigation"}


def test_the_run_link_escapes_the_execution_id():
    svc = FakeService({"a1": _asset()})
    out = _run(svc, items=["a1"], ctx_args={"execution_id": "a b&c"})
    assert out["reference"] == "/workflows/executions?executionId=a%20b%26c"


def test_the_run_link_fits_the_route_limit():
    svc = FakeService({"a1": _asset()})
    out = _run(svc, items=["a1"], ctx_args={"execution_id": "x" * 400})
    assert len(out["reference"]) <= 512


def test_the_hold_id_is_always_the_stable_default():
    # There is no hold_id setting: a stray config value cannot make a new hold per run.
    svc = FakeService({"a1": _asset()})
    _run(svc, items=["a1"], hold_id="{{run-specific}}")
    assert svc.writes()[0][2] == h._default_hold_id("p-1", "retention", "a1")
    assert not any(p["name"] == "hold_id" for p in _MANIFEST["parameters"])


# ---------------------------------------------------------------------------
# Hold slots kept free for people
# ---------------------------------------------------------------------------


def _holds(n):
    return {f"person-{i}": "legal" for i in range(n)}


def test_five_of_the_routes_twenty_slots_stay_free_for_people():
    assert h.PIPELINE_HOLD_CEILING == h.ROUTE_MAX_HOLDS - h.SLOTS_KEPT_FOR_PEOPLE == 15


@pytest.mark.parametrize("dry_run", [False, True])
def test_an_asset_with_15_holds_is_refused_with_no_call(dry_run):
    svc = FakeService({"a1": _asset(holds=_holds(15)), "a2": _asset(holds=_holds(14))})
    out = _run(svc, items=["a1", "a2"], dry_run=dry_run)
    assert out["refused"][0]["asset_id"] == "a1"
    assert out["refused"][0]["code"] == "HOLD_SLOTS_RESERVED"
    assert [c[1] for c in svc.writes()] == ([] if dry_run else ["a2"])
    assert _ids(out["changed"]) == ["a2"]


def test_this_pipelines_own_hold_on_a_full_asset_is_still_unchanged():
    own = h._default_hold_id("p-1", "retention", "a1")
    svc = FakeService({"a1": _asset(holds={**_holds(19), own: "retention"})})
    out = _run(svc, items=["a1"])
    assert out["unchanged"][0]["code"] == "UNCHANGED" and not out["refused"]
    assert svc.writes() == []


# ---------------------------------------------------------------------------
# Required settings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_reason_is_required(reason):
    svc = FakeService({"a1": _asset()})
    with pytest.raises(NodePermanentError, match="reason"):
        _run(svc, items=["a1"], reason=reason)
    assert svc.calls == []


def test_reason_over_1024_characters_fails_before_any_call():
    svc = FakeService({"a1": _asset()})
    with pytest.raises(NodePermanentError, match="1024"):
        _run(svc, items=["a1"], reason="x" * 1025)
    assert svc.calls == []


@pytest.mark.parametrize("kind", ["legal", "compliance", "", None, "Retention "])
def test_only_retention_and_investigation_are_kinds(kind):
    svc = FakeService({"a1": _asset()})
    if kind == "Retention ":  # case and spaces are forgiven, as in set-asset-state
        assert _run(svc, items=["a1"], kind=kind)["changed_count"] == 1
        return
    with pytest.raises(NodePermanentError, match="kind"):
        _run(svc, items=["a1"], kind=kind)
    assert svc.calls == []


# ---------------------------------------------------------------------------
# Same hold id for two runs, re-run is unchanged
# ---------------------------------------------------------------------------


def test_the_default_hold_id_is_the_same_for_two_runs_of_one_pipeline():
    svc = FakeService({"a1": _asset()})
    first = _run(svc, items=["a1"], ctx_args={"execution_id": "exec-1"})
    again = _run(svc, items=["a1"], ctx_args={"execution_id": "exec-2"})
    assert first["changed_count"] == 1
    assert again["changed_count"] == 0 and _ids(again["unchanged"]) == ["a1"]
    assert len(svc.assets["a1"]["holds"]) == 1
    assert len(svc.writes()) == 1  # the second run found the hold on the read and wrote nothing
    assert first["holds"] == again["holds"]
    # the run link of the second run is not stored: the first run's hold keeps its link
    assert first["reference"] != again["reference"]


def test_the_default_hold_id_differs_by_pipeline_kind_and_asset():
    svc = FakeService({"a1": _asset(), "a2": _asset()})
    _run(svc, items=["a1", "a2"], kind="retention")
    _run(svc, items=["a1"], kind="investigation")
    _run(svc, items=["a1"], kind="retention", ctx_args={"pipeline_id": "p-2"})
    ids_a1 = set(svc.assets["a1"]["holds"])
    assert len(ids_a1) == 3
    assert not (set(svc.assets["a2"]["holds"]) & ids_a1)
    for hold_id in ids_a1:
        assert 1 <= len(hold_id) <= 64 and all(c.isalnum() or c in "_-" for c in hold_id)


def test_a_hold_the_route_answers_unchanged_is_unchanged():
    svc = FakeService({"a1": _asset(), "a2": _asset()})
    real = svc.list_holds

    def blind(asset_id):  # a read that missed the hold: the route's own no-op still holds
        out = real(asset_id)
        out["holds"] = []
        return out

    first = _run(svc, items=["a1"])
    with patch.object(svc, "list_holds", side_effect=blind):
        again = _run(svc, items=["a1"])
    assert first["changed_count"] == 1 and again["unchanged_count"] == 1 and not again["changed"]


# ---------------------------------------------------------------------------
# Refusals and conflicts
# ---------------------------------------------------------------------------


def test_a_purging_asset_is_refused_with_the_code_and_others_still_run():
    svc = FakeService({"a1": _asset(state="purging"), "a2": _asset()})
    out = _run(svc, items=["a1", "a2"])
    assert out["refused"] == [{"asset_id": "a1", "code": "INVALID_STATE", "reason": "purging"}]
    assert _ids(out["changed"]) == ["a2"]
    assert out["items"] == [{"asset_id": "a2"}]


def test_a_missing_asset_is_refused_not_a_crash():
    out = _run(FakeService({}), items=["ghost"])
    assert out["refused"][0]["asset_id"] == "ghost" and out["refused"][0]["code"] == "NOT_FOUND"


def test_a_revision_conflict_the_layer_let_through_is_refused_and_not_retried_by_the_node():
    svc = FakeService({"a1": _asset()})
    svc.conflicts["a1"] = 5
    out = _run(svc, items=["a1"])
    assert out["refused"][0]["code"] == "REVISION_CONFLICT"
    assert len(svc.writes()) == 1 and svc.assets["a1"]["holds"] == {}


def test_fail_on_refused_fails_after_every_item_was_tried():
    svc = FakeService({"a1": _asset(state="purging"), "a2": _asset()})
    with pytest.raises(NodePermanentError, match="1 of 2 assets were refused"):
        _run(svc, items=["a1", "a2"], fail_on_refused=True)
    assert len(svc.assets["a2"]["holds"]) == 1


def test_a_server_error_propagates_so_the_runtime_can_retry():
    svc = FakeService({"a1": _asset()})
    with patch.object(
        svc,
        "list_holds",
        side_effect=ServiceFailedError("x", status_code=503, code="E", details={}),
    ):
        with pytest.raises(ServiceFailedError):
            _run(svc, items=["a1"])


# ---------------------------------------------------------------------------
# dry_run and the cap
# ---------------------------------------------------------------------------


def test_dry_run_reads_and_writes_nothing():
    svc = FakeService({"a1": _asset(), "a2": _asset(holds={})})
    out = _run(svc, items=["a1", "a2"], dry_run=True)
    assert out["dry_run"] is True and out["changed_count"] == 2
    assert out["changed"][0]["code"] == "WOULD_CHANGE"
    assert svc.writes() == [] and all(not a["holds"] for a in svc.assets.values())


def test_dry_run_reports_an_existing_hold_as_unchanged():
    svc = FakeService({"a1": _asset()})
    _run(svc, items=["a1"])
    out = _run(svc, items=["a1"], dry_run=True)
    assert out["unchanged_count"] == 1 and out["changed_count"] == 0


def test_items_over_the_tenant_cap_fail_with_no_call():
    svc = FakeService({f"a{i}": _asset() for i in range(4)})
    with pytest.raises(NodePermanentError, match="over the limit of 3"):
        _run(svc, items=list(svc.assets), limit=3)
    assert svc.calls == []


def test_max_items_lowers_the_cap_and_cannot_raise_it():
    svc = FakeService({f"a{i}": _asset() for i in range(4)})
    with pytest.raises(NodePermanentError, match="limit of 2"):
        _run(svc, items=list(svc.assets), limit=100, max_items=2)
    with pytest.raises(NodePermanentError, match="limit of 3"):
        _run(svc, items=list(svc.assets), limit=3, max_items=50)
    assert svc.calls == []


def test_the_tenant_limit_read_failing_fails_the_step_with_no_call():
    svc = FakeService({"a1": _asset()})
    ctx = _ctx({"items": ["a1"], "kind": "retention", "reason": "r"})
    ctx.assets = svc
    err = ServiceFailedError("down", status_code=503, code="HTTP_503", details={})
    with patch.object(h, "read_pipeline_limits", side_effect=err):
        with pytest.raises(ServiceFailedError):
            h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert svc.calls == []


# ---------------------------------------------------------------------------
# Targets and empty
# ---------------------------------------------------------------------------


def test_an_empty_items_list_fails_unless_fail_when_empty_is_off():
    svc = FakeService({"a1": _asset()})
    with pytest.raises(NodePermanentError, match="Nothing to act on"):
        _run(svc, items=[])
    out = _run(svc, items=[], fail_when_empty=False)
    assert out["changed_count"] == 0 and out["items"] == [] and out["holds"] == []
    assert svc.calls == []


def test_items_come_from_the_upstream_payload_and_duplicates_count_once():
    svc = FakeService({"a1": _asset()})
    out = _run(svc, data={"items": [{"asset_id": "a1"}, {"asset_id": "a1"}]})
    assert out["changed_count"] == 1 and len(svc.writes()) == 1
