"""set-storage-tier 1.0.0 — what is asked of the bulk placement route, and how it is reported."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from handler import bulk_request_id  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceFailedError  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _item(asset_id, rep_id=None, outcome="queued", reason=None):
    out = {"assetId": asset_id, "outcome": outcome}
    if rep_id:
        out["representationId"] = rep_id
    if reason:
        out["reason"] = reason
        out["message"] = f"{reason} message"
    return out


def _rep(rep_id, *purposes):
    return {"representationId": rep_id, "purposes": list(purposes)}


#: What each asset holds: a source file, a viewing proxy and a thumbnail.
TREE = {
    "a-1": [
        _rep("rep-1", "source/original"),
        _rep("rep-proxy", "proxy/viewing"),
        _rep("rep-thumb", "still/thumbnail"),
    ],
    "a-2": [_rep("rep-2", "source/original")],
    "a-3": [_rep("rep-3", "source/original")],
    "a-7": [_rep("rep-7", "source/original")],
    "a-9": [_rep("rep-9a", "proxy/viewing")],
}


def _bulk_view(count, *, reused=False, **statuses):
    """What a real POST /assets/bulk/tier answers (``_bulk_view`` in storage_tiering.py,
    camel-cased by json_response): the bulk and its counts by item status, no items."""
    summary = {
        "total": count,
        "pending": 0,
        "queued": 0,
        "alreadyInClass": 0,
        "refused": 0,
        "completed": 0,
        "failed": 0,
        "stalled": 0,
    }
    summary.update(statuses)
    if not statuses:
        summary["pending"] = count  # just created: a worker decides each item later
    return {
        "bulkId": "tb-1",
        "requestId": "sst-x",
        "status": "open",
        "tier": "offline",
        "targetTier": "offline",
        "targetStorageClass": None,
        "includeDerived": False,
        "reused": reused,
        "summary": summary,
    }


def _dry_run_view(items, **outcomes):
    """What a dry run answers: one outcome per item, and the counts by outcome."""
    rows = [
        _item(i["assetId"], i["representationId"], outcomes.get(i["representationId"], "queued"))
        for i in items
    ]
    return {
        "bulkId": None,
        "dryRun": True,
        "targetTier": "offline",
        "targetStorageClass": None,
        "items": rows,
        "summary": {},
    }


class _Assets:
    def __init__(self, result=None, tree=None):
        self.tree = TREE if tree is None else tree
        self.result = result  # None: the route's own shape for the call
        self.calls: list[dict[str, Any]] = []

    def list_representations(self, asset_id):
        return self.tree.get(asset_id, [])

    def request_bulk_tier(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        if self.result is not None:
            return self.result
        if kwargs.get("dry_run"):
            return _dry_run_view(kwargs["items"])
        return _bulk_view(len(kwargs["items"]))


def _ctx(assets, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_tier",
        correlation_id="c1",
        node_id="set-storage-tier",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-set-storage-tier"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = assets
    return ctx


def _run(ctx, data):
    return h.handler.__wrapped__(ctx, NodeInput(data=data))


PRODUCED = [
    {"asset_id": "a-1", "representation_id": "rep-1", "purposes": ["source/original"]},
    {"asset_id": "a-1", "representation_id": "rep-1", "purposes": ["source/original"]},
    {"asset_id": "a-1", "representation_id": "rep-proxy", "purposes": ["proxy/viewing"]},
    {"assetId": "a-2", "representationId": None},
    "a-3",
    42,
]


def test_the_request_id_is_stable_per_step_and_execution():
    assert bulk_request_id("exec-1", "n_tier") == bulk_request_id("exec-1", "n_tier")
    assert bulk_request_id("exec-1", "n_tier") != bulk_request_id("exec-2", "n_tier")
    assert bulk_request_id("exec-1", "n_tier").startswith("sst-")


def test_a_batch_payload_is_moved_as_the_service_with_an_idempotent_request_id():
    assets = _Assets()
    out = _run(_ctx(assets, tier="offline"), {"params": {"batch": {"produced": PRODUCED}}})
    (call,) = assets.calls
    assert call["request_id"] == bulk_request_id("exec-1", "n_tier")
    assert call["tier"] == "offline" and call["storage_class"] is None
    # Entries naming a representation keep it (even a proxy); bare ids resolve to the source.
    assert call["items"] == [
        {"assetId": "a-1", "representationId": "rep-1"},
        {"assetId": "a-1", "representationId": "rep-proxy"},
        {"assetId": "a-2", "representationId": "rep-2"},
        {"assetId": "a-3", "representationId": "rep-3"},
    ]
    assert call["dry_run"] is False and "include_derived" not in call
    assert out.data["bulk_id"] == "tb-1" and out.data["target_tier"] == "offline"
    # A real run: the bulk took all four, a worker decides them later.
    assert (out.data["pending"], out.data["queued"], out.data["refused_count"]) == (4, 0, 0)
    assert out.data["refused"] == [] and out.data["item_count"] == 4
    assert_output_matches_manifest(out.data, _MANIFEST, handle="placement")


class TestPickingTheFiles:
    def _items(self, config, data):
        assets = _Assets()
        _run(_ctx(assets, **config), data)
        return assets.calls[0]["items"]

    def test_default_settings_on_a_bare_asset_id_move_only_the_source(self):
        assert self._items({}, {"assetId": "a-1"}) == [
            {"assetId": "a-1", "representationId": "rep-1"}
        ]
        assert self._items({"items": "a-1"}, {}) == [
            {"assetId": "a-1", "representationId": "rep-1"}
        ]

    def test_scope_asset_sends_every_file_as_explicit_entries(self):
        assert self._items({"scope": "asset"}, {"assetId": "a-1"}) == [
            {"assetId": "a-1", "representationId": "rep-1"},
            {"assetId": "a-1", "representationId": "rep-proxy"},
            {"assetId": "a-1", "representationId": "rep-thumb"},
        ]

    def test_explicit_representation_ids_win_over_purposes(self):
        items = self._items(
            {"representation_ids": ["rep-thumb"], "purposes": ["source/original"]},
            {"assetId": "a-1"},
        )
        assert items == [{"assetId": "a-1", "representationId": "rep-thumb"}]

    def test_an_item_with_its_own_representation_id_moves_that_file(self):
        items = self._items(
            {}, {"representations": [{"asset_id": "a-1", "representation_id": "rep-proxy"}]}
        )
        assert items == [{"assetId": "a-1", "representationId": "rep-proxy"}]

    def test_item_purposes_pick_files_of_that_item(self):
        items = self._items(
            {}, {"representations": [{"asset_id": "a-1", "purposes": ["still/thumbnail"]}]}
        )
        assert items == [{"assetId": "a-1", "representationId": "rep-thumb"}]

    def test_purposes_that_match_nothing_fail_the_step_and_ask_nothing_of_the_service(self):
        assets = _Assets()
        with pytest.raises(NodePermanentError, match="no representation with purposes") as err:
            _run(_ctx(assets, purposes=["proxy/reframe"]), {"assetId": "a-1"})
        assert not isinstance(err.value, NodeTransientError)
        with pytest.raises(NodePermanentError, match="no representation with purposes"):
            _run(_ctx(assets), {"assetId": "a-9"})  # a-9 has no source file
        assert assets.calls == []

    def test_scope_representations_with_nothing_picked_fails_the_step(self):
        assets = _Assets()
        with pytest.raises(NodePermanentError):
            _run(_ctx(assets, representation_ids=["rep-elsewhere"]), {"assetId": "a-9"})
        with pytest.raises(NodePermanentError, match="no representations"):
            _run(_ctx(assets, scope="asset"), {"assetId": "a-none"})
        assert assets.calls == []

    def test_a_failed_tree_read_passes_the_typed_error_through(self):
        class _Down(_Assets):
            def list_representations(self, asset_id):
                raise ServiceFailedError("down", status_code=503, code="HTTP_503", details={})

        with pytest.raises(NodeTransientError):
            _run(_ctx(_Down()), {"assetId": "a-1"})


def test_an_exact_class_overrides_the_tier():
    assets = _Assets()
    _run(_ctx(assets, tier="offline", storage_class="glacier_ir"), {"assetId": "a-1"})
    assert assets.calls[0]["storage_class"] == "GLACIER_IR" and assets.calls[0]["tier"] is None
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-1"}]


def test_the_trigger_asset_is_the_fallback_item():
    assets = _Assets()
    _run(_ctx(assets), {"subject": {"assetId": "a-7", "representationId": "rep-7"}})
    assert assets.calls[0]["items"] == [{"assetId": "a-7", "representationId": "rep-7"}]


def test_a_dry_runs_refused_items_are_named_and_optionally_fail_the_step():
    result = {
        "bulkId": "tb-2",
        "targetStorageClass": "DEEP_ARCHIVE",
        "targetTier": "offline",
        "items": [
            _item("a-1", "rep-1"),
            _item("a-2", outcome="refused", reason="TIERING_NOT_ENABLED"),
        ],
        "summary": {"queued": 1, "already_in_class": 0, "refused": 1},
    }
    out = _run(_ctx(_Assets(result), dry_run=True), {"items": ["a-1", "a-2"]})
    assert out.data["refused"] == [
        {
            "asset_id": "a-2",
            "representation_id": "rep-2",
            "reason": "TIERING_NOT_ENABLED",
            "message": "TIERING_NOT_ENABLED message",
        }
    ]
    assert out.data["refused_count"] == 1
    with pytest.raises(NodePermanentError, match="TIERING_NOT_ENABLED"):
        _run(_ctx(_Assets(result), dry_run=True, fail_on_refused=True), {"items": ["a-1", "a-2"]})


def test_whole_request_refusals_and_outages_are_classified():
    with pytest.raises(NodePermanentError, match="INVALID_STORAGE_CLASS"):
        _run(
            _ctx(_Assets(StorageTierRefusedError("bad", code="INVALID_STORAGE_CLASS"))),
            {"assetId": "a-1"},
        )
    with pytest.raises(NodeTransientError):
        _run(_ctx(_Assets(RuntimeError("503"))), {"assetId": "a-1"})


def test_nothing_to_move_and_bad_tier_are_permanent():
    with pytest.raises(NodePermanentError, match="Nothing to move"):
        _run(_ctx(_Assets()), {})
    with pytest.raises(NodePermanentError, match="not a storage tier"):
        _run(_ctx(_Assets(), tier="frozen"), {"assetId": "a-1"})


def test_dry_run_is_passed_through_and_reported():
    assets = _Assets()
    out = _run(_ctx(assets, dry_run=True), {"assetId": "a-1"})
    assert assets.calls[0]["dry_run"] is True and out.data["dry_run"] is True
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-1"}]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="placement")


def _request_id_in_iteration(index):
    assets = _Assets()
    ctx = _ctx(assets, tier="offline")
    ctx.chunk_index = index
    _run(ctx, {"params": {"batch": {"produced": PRODUCED}}})
    return assets.calls[0]["request_id"]


def test_two_map_iterations_send_two_request_ids_and_a_retry_sends_one():
    assert _request_id_in_iteration(0) != _request_id_in_iteration(1)
    assert _request_id_in_iteration(1) == _request_id_in_iteration(1)
    assert _request_id_in_iteration(None) == bulk_request_id("exec-1", "n_tier")


def test_nothing_to_move_succeeds_empty_when_fail_when_empty_is_off():
    assets = _Assets()
    out = _run(_ctx(assets, fail_when_empty=False), {})
    assert out.data["item_count"] == 0 and out.data["queued"] == 0
    assert out.data["refused"] == [] and out.data["bulk_id"] == ""
    assert assets.calls == []
    assert_output_matches_manifest(out.data, _MANIFEST, handle="placement")


def test_the_text_false_is_not_a_dry_run_and_junk_fails():
    assets = _Assets()
    _run(_ctx(assets, tier="offline", dry_run="false"), {"assetId": "a-1"})
    assert assets.calls[0]["dry_run"] is False
    with pytest.raises(NodePermanentError, match="dry_run must be true or false"):
        _run(_ctx(_Assets(), dry_run="maybe"), {"assetId": "a-1"})


def test_a_separator_inside_an_id_cannot_make_two_request_ids_equal():
    assert bulk_request_id("e|i", "x", "") != bulk_request_id("e", "i|x", "")


def test_an_items_own_file_moves_when_no_setting_names_one():
    assets = _Assets()
    _run(
        _ctx(assets, tier="offline"),
        {"items": [{"asset_id": "a-1", "representation_id": "rep-proxy"}]},
    )
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-proxy"}]


def test_with_nothing_on_the_item_the_source_moves():
    assets = _Assets()
    _run(_ctx(assets, tier="offline"), {"items": ["a-1"]})
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-1"}]


def test_the_authors_purposes_beat_the_items_file():
    assets = _Assets()
    item = {"asset_id": "a-1", "representation_id": "rep-1"}
    _run(_ctx(assets, tier="offline", purposes=["still/thumbnail"]), {"items": [item]})
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-thumb"}]


def test_another_assets_representation_is_refused_and_not_sent():
    """Live finding U-4: such an item vanished (1 item, 0 queued, 0 refused)."""
    assets = _Assets()
    item = {"asset_id": "a-2", "representation_id": "rep-1"}  # rep-1 is a-1's
    out = _run(_ctx(assets, tier="offline"), {"items": [item, "a-1"]})
    assert assets.calls[0]["items"] == [{"assetId": "a-1", "representationId": "rep-1"}]
    (refusal,) = [r for r in out.data["refused"] if r["asset_id"] == "a-2"]
    assert refusal["reason"] == "REPRESENTATION_NOT_ON_ASSET"
    assert "not on asset a-2" in refusal["message"]
    data = out.data
    assert data["item_count"] == (
        data["queued"]
        + data["already_in_class"]
        + data["already_readable"]
        + data["pending"]
        + data["refused_count"]
    )
    with pytest.raises(NodePermanentError, match="REPRESENTATION_NOT_ON_ASSET"):
        _run(_ctx(_Assets(), tier="offline", fail_on_refused=True), {"items": [item]})


def test_only_foreign_representations_make_no_call_and_are_all_refused():
    assets = _Assets()
    item = {"asset_id": "a-2", "representation_id": "rep-1"}
    out = _run(_ctx(assets, tier="offline"), {"items": [item]})
    assert assets.calls == []
    assert (out.data["item_count"], out.data["refused_count"], out.data["queued"]) == (1, 1, 0)
    assert_output_matches_manifest(out.data, _MANIFEST, handle="placement")


# --- what the route really answers (review round 7, R7-1) ---------------------


def test_a_real_run_of_two_valid_items_is_two_pending_and_no_refusal():
    out = _run(_ctx(_Assets(), tier="offline"), {"items": ["a-1", "a-2"]})
    data = out.data
    assert (data["pending"], data["queued"], data["refused_count"]) == (2, 0, 0)
    assert data["item_count"] == 2
    _run(_ctx(_Assets(), tier="offline", fail_on_refused=True), {"items": ["a-1", "a-2"]})
    assert_output_matches_manifest(data, _MANIFEST, handle="placement")


def test_a_reused_bulk_that_moved_on_is_counted_from_its_summary():
    view = _bulk_view(5, reused=True, pending=1, queued=1, completed=1, alreadyInClass=1, failed=1)
    items = {
        "items": ["a-1", "a-2", "a-3", "a-7", {"asset_id": "a-1", "representation_id": "rep-proxy"}]
    }
    data = _run(_ctx(_Assets(view), tier="offline"), items).data
    assert (data["pending"], data["queued"], data["already_in_class"]) == (1, 2, 1)
    assert data["refused_count"] == 1 and data["refused"] == []  # a count only
    total = data["queued"] + data["already_in_class"] + data["already_readable"] + data["pending"]
    assert data["item_count"] == total + data["refused_count"] == 5
    with pytest.raises(NodePermanentError, match="1 of 5"):
        _run(_ctx(_Assets(view), tier="offline", fail_on_refused=True), items)


def test_a_reused_bulk_still_pending_does_not_fail_a_healthy_step():
    view = _bulk_view(2, reused=True, pending=2)
    data = _run(
        _ctx(_Assets(view), tier="offline", fail_on_refused=True), {"items": ["a-1", "a-2"]}
    ).data
    assert (data["pending"], data["refused_count"]) == (2, 0)


def test_snake_case_summary_keys_are_read_too():
    view = _bulk_view(2, reused=True)
    view["summary"] = {"total": 2, "pending": 0, "already_in_class": 2}
    data = _run(_ctx(_Assets(view), tier="offline"), {"items": ["a-1", "a-2"]}).data
    assert data["already_in_class"] == 2


def test_a_reused_bulk_counting_fewer_items_retries_the_step():
    """The bulk's item rows are read without a consistent read, so a reused bulk can lag."""
    view = _bulk_view(2, reused=True, pending=1)
    with pytest.raises(NodeTransientError, match="retrying"):
        _run(_ctx(_Assets(view), tier="offline"), {"items": ["a-1", "a-2"]})


def test_a_first_answer_counting_fewer_items_is_a_contract_error():
    view = _bulk_view(2, reused=False, pending=1)
    with pytest.raises(NodeContractError) as caught:
        _run(_ctx(_Assets(view), tier="offline"), {"items": ["a-1", "a-2"]})
    assert not isinstance(caught.value, NodeTransientError)


@pytest.mark.parametrize("reused", [True, False])
def test_an_answer_counting_more_items_than_sent_is_a_contract_error(reused):
    view = _bulk_view(2, reused=reused, pending=3)
    with pytest.raises(NodeContractError) as caught:
        _run(_ctx(_Assets(view), tier="offline"), {"items": ["a-1", "a-2"]})
    assert not isinstance(caught.value, NodeTransientError)


def test_already_readable_is_its_own_number_never_a_refusal():
    def answer(**kwargs):
        return _dry_run_view(kwargs["items"], **{"rep-2": "already_readable"})

    assets = _Assets()
    assets.request_bulk_tier = lambda **kw: (assets.calls.append(kw), answer(**kw))[1]
    data = _run(
        _ctx(assets, tier="offline", dry_run=True, fail_on_refused=True), {"items": ["a-1", "a-2"]}
    ).data
    assert (data["queued"], data["already_readable"], data["refused_count"]) == (1, 1, 0)


def test_a_dry_run_that_leaves_an_item_out_is_no_outcome():
    assets = _Assets({"bulkId": None, "items": [_item("a-1", "rep-1")], "summary": {}})
    data = _run(_ctx(assets, tier="offline", dry_run=True), {"items": ["a-1", "a-2"]}).data
    assert [r["reason"] for r in data["refused"]] == ["NO_OUTCOME"]


def test_each_asset_is_read_once_per_step():
    class _Counting(_Assets):
        def __init__(self):
            super().__init__()
            self.reads: list[str] = []

        def list_representations(self, asset_id):
            self.reads.append(asset_id)
            return super().list_representations(asset_id)

    for config in ({}, {"scope": "asset"}):
        assets = _Counting()
        _run(_ctx(assets, tier="offline", **config), {"items": ["a-1", "a-2"]})
        assert sorted(assets.reads) == ["a-1", "a-2"]
