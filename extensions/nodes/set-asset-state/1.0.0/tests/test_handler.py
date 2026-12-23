"""set-asset-state 1.0.0: the guards, each action, and what a second run does.

The fake below behaves like the asset service for the calls the node makes: lifecycle
states, a rev that rises on every write, holds, a source guard and per-asset bulk results.
Every write is logged in ``calls`` so a test can say "nothing was written".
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
WRITES = ("archive", "unarchive", "restore", "bulk_trash", "remove")


def _refuse(status, code, **details):
    return ServiceRefusedError("refused", status_code=status, code=code, details=details)


class FakeService:
    """The asset service as the node sees it, through ``ctx.assets``."""

    def __init__(self, assets):
        # assets: id -> {"state", "rev", "reps": {rep_id: [purposes]}, "held"}
        self.assets = assets
        self.calls: list[tuple] = []
        self.stale = {}  # asset id -> writes answered REVISION_CONFLICT before one succeeds
        self.not_attempted_once: set[str] = set()
        self.remove_404: set[tuple[str, str]] = set()
        self.read_fails: set[str] = set()

    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]

    def read_asset(self, asset_id):
        self.calls.append(("read", asset_id))
        if asset_id in self.read_fails or asset_id not in self.assets:
            raise _refuse(404, "NOT_FOUND")
        a = self.assets[asset_id]
        return {
            "assetId": asset_id,
            "rev": a["rev"],
            "lifecycle": {"state": a["state"]},
            "representations": [
                {"representationId": r, "purposes": p} for r, p in a["reps"].items()
            ],
        }

    def list_representations(self, asset_id):
        return self.read_asset(asset_id)["representations"]

    def _check(self, name, asset_id, expected_rev, start_states):
        a = self.assets[asset_id]
        if self.stale.get(asset_id, 0) > 0:
            self.stale[asset_id] -= 1
            a["rev"] += 1  # someone else wrote
        if expected_rev != a["rev"]:
            raise _refuse(409, "REVISION_CONFLICT", assetId=asset_id)
        if a.get("held"):
            raise _refuse(409, "INVALID_STATE", state="held", assetId=asset_id)
        if a["state"] not in start_states:
            raise _refuse(409, "INVALID_STATE", state=a["state"], assetId=asset_id)

    def _move(self, name, asset_id, rev, starts, to):
        self.calls.append((name, asset_id, rev))
        self._check(name, asset_id, rev, starts)
        a = self.assets[asset_id]
        a["state"] = to
        a["rev"] += 1
        return {"assetId": asset_id, "changed": True}

    def archive_asset(self, asset_id, *, expected_rev, reason=None):
        return self._move("archive", asset_id, expected_rev, {"active"}, "archived")

    def unarchive_asset(self, asset_id, *, expected_rev):
        return self._move("unarchive", asset_id, expected_rev, {"archived"}, "active")

    def restore_asset(self, asset_id, *, expected_rev):
        return self._move("restore", asset_id, expected_rev, {"trashed"}, "active")

    def bulk_trash(self, items, *, reason=None):
        self.calls.append(("bulk_trash", [i["assetId"] for i in items], reason))
        assert len(items) <= 500
        results = []
        for item in items:
            asset_id = item["assetId"]
            if asset_id in self.not_attempted_once:
                self.not_attempted_once.discard(asset_id)
                results.append({"assetId": asset_id, "result": "notAttempted"})
                continue
            try:
                self._check("trash", asset_id, item["expectedRev"], {"active", "archived"})
            except ServiceRefusedError as err:
                row = {"assetId": asset_id, "result": "rejected", "code": err.code}
                if "state" in err.details:
                    row["status"] = err.details["state"]
                results.append(row)
                continue
            self.assets[asset_id]["state"] = "trashed"
            self.assets[asset_id]["rev"] += 1
            results.append({"assetId": asset_id, "result": "deleted"})
        return {"results": results}

    def remove_representation(self, asset_id, rep_id, *, expected_rev, reason=None):
        self.calls.append(("remove", asset_id, rep_id, expected_rev))
        a = self.assets[asset_id]
        if (asset_id, rep_id) in self.remove_404 or rep_id not in a["reps"]:
            raise _refuse(404, "NOT_FOUND")
        self._check("remove", asset_id, expected_rev, {"active"})
        if "source/original" in a["reps"][rep_id]:
            raise _refuse(409, "REPRESENTATION_NOT_REMOVABLE", reason="source_original")
        del a["reps"][rep_id]
        a["rev"] += 1
        return {"assetId": asset_id, "representationId": rep_id, "rev": a["rev"]}


def _asset(state="active", rev=1, reps=None, held=False):
    return {"state": state, "rev": rev, "reps": reps or {}, "held": held}


def _run(service, data=None, limit=100, **config):
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_state",
        correlation_id="c1",
        node_id="set-asset-state",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-set-asset-state"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = service
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")
    return out.data


def _ids(entries):
    return [(e["asset_id"], e.get("representation_id")) for e in entries]


# ---------------------------------------------------------------------------
# Each action on one asset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action,start,end",
    [
        ("archive", "active", "archived"),
        ("unarchive", "archived", "active"),
        ("trash", "active", "trashed"),
        ("restore", "trashed", "active"),
    ],
)
def test_each_asset_action_changes_one_asset(action, start, end):
    svc = FakeService({"a1": _asset(start)})
    out = _run(svc, items=["a1"], action=action, reason="because")
    assert _ids(out["changed"]) == [("a1", None)]
    assert out["changed_count"] == 1 and out["unchanged_count"] == 0 and out["refused_count"] == 0
    assert svc.assets["a1"]["state"] == end
    assert out["items"] == [{"asset_id": "a1"}]


def test_remove_one_representation():
    svc = FakeService({"a1": _asset(reps={"src": ["source/original"], "px": ["proxy/viewing"]})})
    out = _run(
        svc,
        items=[{"asset_id": "a1", "representation_id": "px"}],
        scope="representations",
        action="remove",
    )
    assert _ids(out["changed"]) == [("a1", "px")]
    assert list(svc.assets["a1"]["reps"]) == ["src"]


# ---------------------------------------------------------------------------
# Already in the wanted state, and the second run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action,state",
    [("archive", "archived"), ("unarchive", "active"), ("trash", "trashed"), ("restore", "active")],
)
def test_asset_already_in_the_wanted_state_is_unchanged_and_not_written(action, state):
    svc = FakeService({"a1": _asset(state)})
    out = _run(svc, items=["a1"], action=action)
    assert _ids(out["unchanged"]) == [("a1", None)] and not out["changed"]
    assert svc.writes() == []
    assert out["items"] == [{"asset_id": "a1"}]


@pytest.mark.parametrize(
    "action,start", [("archive", "active"), ("trash", "active"), ("restore", "trashed")]
)
def test_the_same_step_run_twice_changes_nothing_the_second_time(action, start):
    svc = FakeService({"a1": _asset(start), "a2": _asset(start)})
    first = _run(svc, items=["a1", "a2"], action=action)
    writes_after_first = len(svc.writes())
    second = _run(svc, items=["a1", "a2"], action=action)
    assert first["changed_count"] == 2
    assert second["changed_count"] == 0 and second["unchanged_count"] == 2
    assert len(svc.writes()) == writes_after_first


def test_remove_run_twice_second_run_finds_the_representation_gone():
    svc = FakeService({"a1": _asset(reps={"px": ["proxy/viewing"]})})
    kw = {
        "items": [{"asset_id": "a1", "representation_id": "px"}],
        "scope": "representations",
        "action": "remove",
    }
    assert _run(svc, **kw)["changed_count"] == 1
    again = _run(svc, **kw)
    assert again["changed_count"] == 0 and _ids(again["unchanged"]) == [("a1", "px")]


# ---------------------------------------------------------------------------
# Revision conflicts
# ---------------------------------------------------------------------------


def test_a_stale_rev_that_clears_on_the_second_try():
    svc = FakeService({"a1": _asset(rev=4)})
    svc.stale["a1"] = 1
    out = _run(svc, items=["a1"], action="archive")
    assert out["changed_count"] == 1 and svc.assets["a1"]["state"] == "archived"
    assert [c[0] for c in svc.calls].count("archive") == 2


def test_a_rev_that_never_clears_is_refused_after_three_tries():
    svc = FakeService({"a1": _asset()})
    svc.stale["a1"] = 99
    out = _run(svc, items=["a1"], action="archive")
    assert out["refused"][0]["code"] == "REVISION_CONFLICT" and out["changed_count"] == 0
    assert [c[0] for c in svc.calls].count("archive") == 3
    assert svc.assets["a1"]["state"] == "active"


def test_a_bulk_trash_conflict_is_reread_and_retried_then_gives_up_after_three_sends():
    svc = FakeService({"ok": _asset(rev=1), "bad": _asset(rev=1)})
    svc.stale["ok"] = 1
    svc.stale["bad"] = 99
    out = _run(svc, items=["ok", "bad"], action="trash")
    assert _ids(out["changed"]) == [("ok", None)]
    assert (
        out["refused"][0]["asset_id"] == "bad" and out["refused"][0]["code"] == "REVISION_CONFLICT"
    )
    sent_bad = [c for c in svc.calls if c[0] == "bulk_trash" and "bad" in c[1]]
    assert len(sent_bad) == 3


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_an_asset_under_a_hold_is_refused_with_state_held():
    svc = FakeService({"a1": _asset(held=True), "a2": _asset()})
    out = _run(svc, items=["a1", "a2"], action="archive")
    assert out["refused"] == [{"asset_id": "a1", "code": "INVALID_STATE", "reason": "held"}]
    assert _ids(out["changed"]) == [("a2", None)]


def test_a_held_asset_in_a_bulk_trash_is_refused():
    svc = FakeService({"a1": _asset(held=True)})
    out = _run(svc, items=["a1"], action="trash")
    assert out["refused"] == [{"asset_id": "a1", "code": "INVALID_STATE", "reason": "held"}]


def test_a_wrong_state_asset_is_refused_with_code_and_state():
    svc = FakeService({"a1": _asset("trashed")})
    out = _run(svc, items=["a1"], action="archive")
    assert out["refused"] == [{"asset_id": "a1", "code": "INVALID_STATE", "reason": "trashed"}]


def test_a_missing_asset_is_refused_not_a_crash():
    out = _run(FakeService({}), items=["ghost"], action="archive")
    assert out["refused"][0]["code"] == "NOT_FOUND"


def test_fail_on_refused_off_reports_and_continues():
    svc = FakeService({"a1": _asset("trashed"), "a2": _asset()})
    out = _run(svc, items=["a1", "a2"], action="archive", fail_on_refused=False)
    assert out["refused_count"] == 1 and out["changed_count"] == 1


def test_fail_on_refused_on_fails_after_every_item_was_tried():
    svc = FakeService({"a1": _asset("trashed"), "a2": _asset()})
    with pytest.raises(NodePermanentError, match="1 of 2 assets were refused"):
        _run(svc, items=["a1", "a2"], action="archive", fail_on_refused=True)
    assert svc.assets["a2"]["state"] == "archived"  # the second item was still tried


# ---------------------------------------------------------------------------
# The cap
# ---------------------------------------------------------------------------


def test_items_over_the_tenant_cap_fail_with_nothing_changed():
    svc = FakeService({f"a{i}": _asset() for i in range(4)})
    with pytest.raises(NodePermanentError, match="over the limit of 3"):
        _run(svc, items=list(svc.assets), action="archive", limit=3)
    assert svc.writes() == [] and not any(c[0] == "read" for c in svc.calls)


def test_max_items_above_the_tenant_cap_does_not_raise_it():
    svc = FakeService({f"a{i}": _asset() for i in range(4)})
    with pytest.raises(NodePermanentError, match="limit of 3"):
        _run(svc, items=list(svc.assets), action="archive", limit=3, max_items=50)
    assert svc.writes() == []


def test_max_items_below_the_tenant_cap_lowers_it():
    svc = FakeService({f"a{i}": _asset() for i in range(4)})
    with pytest.raises(NodePermanentError, match="limit of 2"):
        _run(svc, items=list(svc.assets), action="archive", limit=100, max_items=2)
    assert svc.writes() == []


def test_501_assets_with_a_cap_of_500_fail_before_any_write():
    svc = FakeService({f"a{i}": _asset() for i in range(501)})
    with pytest.raises(NodePermanentError, match="501 assets is over the limit of 500"):
        _run(svc, items=list(svc.assets), action="trash", limit=500)
    assert svc.calls == []


def test_500_assets_are_trashed_in_one_chunk_of_500():
    svc = FakeService({f"a{i}": _asset() for i in range(500)})
    out = _run(svc, items=list(svc.assets), action="trash", limit=500)
    assert out["changed_count"] == 500
    assert [len(c[1]) for c in svc.calls if c[0] == "bulk_trash"] == [500]


def test_remove_counts_representations_not_assets():
    svc = FakeService({"a1": _asset(reps={"r1": [], "r2": [], "r3": []})})
    with pytest.raises(NodePermanentError, match="3 representations is over the limit of 2"):
        _run(
            svc,
            items=["a1"],
            scope="representations",
            representation_ids=["r1", "r2", "r3"],
            action="remove",
            limit=2,
        )
    assert svc.writes() == []


def test_the_tenant_limit_read_failing_fails_the_step_and_changes_nothing():
    svc = FakeService({"a1": _asset()})
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p",
        execution_id="e",
        instance_id="n",
        correlation_id="c",
        node_id="set-asset-state",
        version="1.0.0",
        node_run_id="nr",
        config={"items": ["a1"], "action": "archive"},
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


# ---------------------------------------------------------------------------
# Setup errors and empty picks
# ---------------------------------------------------------------------------


def test_scope_representations_with_nothing_picked_fails_and_is_not_read_as_all():
    svc = FakeService({"a1": _asset(reps={"r1": ["proxy/viewing"]})})
    with pytest.raises(NodePermanentError):
        _run(svc, items=["a1"], scope="representations", action="remove")
    assert svc.writes() == []


def test_purposes_matching_nothing_fail_and_remove_nothing():
    svc = FakeService({"a1": _asset(reps={"r1": ["proxy/viewing"]})})
    with pytest.raises(NodePermanentError):
        _run(
            svc,
            items=["a1"],
            scope="representations",
            purposes=["master/mezzanine"],
            action="remove",
        )
    assert svc.writes() == []


def test_no_items_anywhere_fails():
    with pytest.raises(NodePermanentError, match="Nothing to act on"):
        _run(FakeService({}), action="archive")


def test_action_remove_with_scope_asset_is_a_setup_error():
    svc = FakeService({"a1": _asset(reps={"r1": []})})
    with pytest.raises(NodePermanentError, match="needs scope 'representations'"):
        _run(svc, items=["a1"], scope="asset", action="remove")
    assert svc.calls == []


def test_remove_with_the_default_scope_is_a_setup_error():
    svc = FakeService({"a1": _asset()})
    with pytest.raises(NodePermanentError, match="needs scope 'representations'"):
        _run(svc, items=["a1"], action="remove")
    assert svc.calls == []


def test_action_trash_with_scope_representations_is_a_setup_error():
    svc = FakeService({"a1": _asset(reps={"r1": []})})
    with pytest.raises(NodePermanentError, match="needs scope 'asset'"):
        _run(svc, items=["a1"], scope="representations", representation_ids=["r1"], action="trash")
    assert svc.calls == []


def test_an_unknown_action_is_a_setup_error():
    with pytest.raises(NodePermanentError, match="not an action"):
        _run(FakeService({}), items=["a1"], action="purge")


def test_the_items_come_from_the_upstream_payload_when_not_set():
    svc = FakeService({"a1": _asset()})
    out = _run(svc, data={"params": {"batch": {"produced": ["a1"]}}}, action="archive")
    assert out["changed_count"] == 1


# ---------------------------------------------------------------------------
# Bulk trash: notAttempted
# ---------------------------------------------------------------------------


def test_bulk_trash_resubmits_not_attempted_assets():
    svc = FakeService({"a1": _asset(), "a2": _asset(), "a3": _asset()})
    svc.not_attempted_once = {"a2", "a3"}
    out = _run(svc, items=["a1", "a2", "a3"], action="trash")
    assert out["changed_count"] == 3 and out["refused_count"] == 0
    assert [c[1] for c in svc.calls if c[0] == "bulk_trash"] == [["a1", "a2", "a3"], ["a2", "a3"]]


def test_bulk_trash_that_never_attempts_an_asset_gives_up_and_refuses_it():
    class Stubborn(FakeService):
        def bulk_trash(self, items, *, reason=None):
            self.calls.append(("bulk_trash", [i["assetId"] for i in items], reason))
            return {"results": [{"assetId": i["assetId"], "result": "notAttempted"} for i in items]}

    svc = Stubborn({"a1": _asset()})
    out = _run(svc, items=["a1"], action="trash")
    assert out["refused"][0]["code"] == "NOT_ATTEMPTED"
    assert len([c for c in svc.calls if c[0] == "bulk_trash"]) == h.BULK_TRASH_ROUNDS


# ---------------------------------------------------------------------------
# dry_run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["archive", "trash"])
def test_dry_run_asset_actions_report_and_write_nothing(action):
    svc = FakeService({"a1": _asset(), "a2": _asset("trashed")})
    out = _run(svc, items=["a1", "a2"], action=action, dry_run=True)
    assert out["dry_run"] is True
    assert _ids(out["changed"]) == [("a1", None)]
    assert svc.writes() == []
    assert svc.assets["a1"]["state"] == "active"


def test_dry_run_remove_reports_and_calls_no_remove():
    svc = FakeService({"a1": _asset(reps={"src": ["source/original"], "r1": [], "r2": []})})
    out = _run(
        svc,
        items=["a1"],
        scope="representations",
        representation_ids=["r1", "r2", "src"],
        action="remove",
        dry_run=True,
    )
    assert _ids(out["changed"]) == [("a1", "r1"), ("a1", "r2")]
    assert out["refused"][0]["reason"] == "source_original"
    assert svc.writes() == []


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------


def test_remove_two_representations_of_one_asset_chains_the_rev():
    svc = FakeService({"a1": _asset(rev=7, reps={"r1": [], "r2": []})})
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["r1", "r2"], action="remove"
    )
    assert out["changed_count"] == 2
    removes = [c for c in svc.calls if c[0] == "remove"]
    assert [(c[2], c[3]) for c in removes] == [("r1", 7), ("r2", 8)]
    assert (
        sum(1 for c in svc.calls if c[0] == "read") == 2
    )  # one read for the asset, one for the tree


def test_remove_of_a_source_original_is_never_sent():
    svc = FakeService({"a1": _asset(reps={"src": ["source/original"]})})
    out = _run(
        svc, items=["a1"], scope="representations", purposes=["source/original"], action="remove"
    )
    assert out["refused"] == [
        {
            "asset_id": "a1",
            "representation_id": "src",
            "code": "REPRESENTATION_NOT_REMOVABLE",
            "reason": "source_original",
        }
    ]
    assert svc.writes() == []


def test_remove_answered_404_is_already_gone():
    svc = FakeService({"a1": _asset(reps={"r1": [], "r2": []})})
    svc.remove_404.add(("a1", "r1"))
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["r1", "r2"], action="remove"
    )
    assert _ids(out["unchanged"]) == [("a1", "r1")]
    assert _ids(out["changed"]) == [("a1", "r2")]
    assert out["refused_count"] == 0


def test_remove_refused_by_the_service_carries_the_reason_and_stops_on_asset_state():
    svc = FakeService({"a1": _asset("archived", reps={"r1": [], "r2": []})})

    def refuse(asset_id, rep_id, *, expected_rev, reason=None):
        svc.calls.append(("remove", asset_id, rep_id, expected_rev))
        raise _refuse(409, "REPRESENTATION_NOT_REMOVABLE", reason="asset_state", state="archived")

    svc.remove_representation = refuse
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["r1", "r2"], action="remove"
    )
    assert [(e["representation_id"], e["code"], e["reason"]) for e in out["refused"]] == [
        ("r1", "REPRESENTATION_NOT_REMOVABLE", "asset_state"),
        ("r2", "REPRESENTATION_NOT_REMOVABLE", "asset_state"),
    ]
    assert len([c for c in svc.calls if c[0] == "remove"]) == 1


def test_remove_stale_rev_is_reread_and_retried():
    svc = FakeService({"a1": _asset(rev=2, reps={"r1": []})})
    svc.stale["a1"] = 1
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["r1"], action="remove"
    )
    assert out["changed_count"] == 1


def test_remove_under_a_hold_is_refused_with_state_held():
    svc = FakeService({"a1": _asset(held=True, reps={"r1": []})})
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["r1"], action="remove"
    )
    assert out["refused"][0]["code"] == "INVALID_STATE" and out["refused"][0]["reason"] == "held"


def test_a_service_failure_propagates_so_the_runtime_can_retry():
    svc = FakeService({"a1": _asset()})

    def boom(*a, **k):
        raise ServiceFailedError("down", status_code=503, code="HTTP_503", details={})

    svc.archive_asset = boom
    with pytest.raises(ServiceFailedError):
        _run(svc, items=["a1"], action="archive")


def test_dry_run_spelled_oddly_is_read_or_rejected_never_live():
    svc = FakeService({"a1": _asset()})
    assert _run(svc, items=["a1"], action="archive", dry_run="TRUE")["dry_run"] is True
    with pytest.raises(NodePermanentError, match="dry_run must be true or false"):
        _run(svc, items=["a1"], action="archive", dry_run="maybe")
    assert svc.writes() == []


def test_source_guard_reads_snake_case_listings_and_string_purposes():
    svc = FakeService({"a1": _asset(reps={"S": ["source/original"]})})
    svc.read_asset = lambda a: {
        "assetId": a,
        "rev": 1,
        "lifecycle": {"state": "active"},
        "representations": [{"representation_id": "S", "purposes": "source/original"}],
    }
    out = _run(
        svc, items=["a1"], scope="representations", representation_ids=["S"], action="remove"
    )
    assert out["refused"][0]["reason"] == "source_original" and svc.writes() == []


def test_a_representation_not_on_the_asset_is_unchanged_without_a_call():
    svc = FakeService({"a1": _asset(reps={"r1": []})})
    out = _run(
        svc,
        items=[{"asset_id": "a1", "representation_id": "gone"}],
        scope="representations",
        action="remove",
    )
    assert _ids(out["unchanged"]) == [("a1", "gone")] and svc.writes() == []


def test_pinned_ids_that_match_nothing_do_not_fall_back_to_other_picks():
    svc = FakeService({"a1": _asset(reps={"A": [], "B": []})})
    with pytest.raises(NodePermanentError, match="refusing to fall back"):
        _run(
            svc,
            items=[{"asset_id": "a1", "representation_id": "B"}],
            scope="representations",
            representation_ids=["gone"],
            action="remove",
        )
    assert svc.writes() == []


def test_no_items_succeeds_empty_when_fail_when_empty_is_off():
    svc = FakeService({})
    out = _run(svc, action="trash", fail_when_empty=False)
    assert (out["changed_count"], out["unchanged_count"], out["refused_count"]) == (0, 0, 0)
    assert out["items"] == [] and out["changed"] == []
    assert svc.writes() == []


def test_the_text_false_is_not_a_live_run_flag_and_junk_fails_with_nothing_changed():
    svc = FakeService({"a1": _asset()})
    out = _run(svc, {"assetId": "a1"}, action="archive", dry_run="false")
    assert out["dry_run"] is False and out["changed_count"] == 1
    svc = FakeService({"a1": _asset()})
    with pytest.raises(NodePermanentError, match="dry_run must be true or false"):
        _run(svc, {"assetId": "a1"}, action="archive", dry_run="maybe")
    assert svc.writes() == []


def test_remove_after_an_unfiltered_search_removes_only_the_nodes_purposes():
    reps = {
        "src": ["source/original"],
        "px": ["proxy/reframe"],
        "view": ["proxy/viewing"],
        "mast": ["master/mezzanine"],
    }
    svc = FakeService({"a1": _asset(reps=reps)})
    # The shape search-assets emits for a search with no purposes filter: no purposes.
    item = {"asset_id": "a1", "kind": "asset", "score": 1.0, "purposes": []}
    out = _run(
        svc, items=[item], scope="representations", purposes=["proxy/reframe"], action="remove"
    )
    assert [c["representation_id"] for c in out["changed"]] == ["px"]
    assert set(svc.assets["a1"]["reps"]) == {"src", "view", "mast"}


def test_find_get_proxy_remove_removes_the_proxy_not_the_matched_source():
    svc = FakeService({"a1": _asset(reps={"src": ["source/original"], "px": ["proxy/viewing"]})})
    found = {"asset_id": "a1", "representation_id": "src"}  # find-assets by checksum
    out = _run(
        svc, items=[found], scope="representations", purposes=["proxy/viewing"], action="remove"
    )
    assert _ids(out["changed"]) == [("a1", "px")]
    assert list(svc.assets["a1"]["reps"]) == ["src"]
