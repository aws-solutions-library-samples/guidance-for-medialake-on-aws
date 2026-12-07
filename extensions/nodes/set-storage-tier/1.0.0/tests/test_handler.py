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
from handler import bulk_request_id, select_items  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from node_middleware import (  # noqa: E402
    NodeContext,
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


class _Assets:
    def __init__(self, result=None):
        self.result = result or {
            "bulkId": "tb-1",
            "targetStorageClass": "DEEP_ARCHIVE",
            "targetTier": "offline",
            "reused": False,
            "items": [_item("a-1", "rep-1"), _item("a-2", outcome="already_in_class")],
            "summary": {"queued": 1, "already_in_class": 1, "refused": 0},
        }
        self.calls: list[dict[str, Any]] = []

    def request_bulk_tier(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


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


class TestSelectItems:
    def test_filters_dedupes_and_accepts_every_spelling(self):
        assert select_items(PRODUCED, purposes=["source/original"]) == [
            {"assetId": "a-1", "representationId": "rep-1"},
            {"assetId": "a-2"},
            {"assetId": "a-3"},
        ]
        assert len(select_items(PRODUCED, purposes=None)) == 4
        assert select_items({"representations": PRODUCED[:1]}, purposes=None) == [
            {"assetId": "a-1", "representationId": "rep-1"}
        ]

    def test_the_request_id_is_stable_per_step_and_execution(self):
        assert bulk_request_id("exec-1", "n_tier") == bulk_request_id("exec-1", "n_tier")
        assert bulk_request_id("exec-1", "n_tier") != bulk_request_id("exec-2", "n_tier")
        assert bulk_request_id("exec-1", "n_tier").startswith("sst-")


def test_a_batch_payload_is_moved_as_the_service_with_an_idempotent_request_id():
    assets = _Assets()
    out = _run(
        _ctx(assets, tier="offline", purposes=["source/original"]),
        {"params": {"batch": {"produced": PRODUCED}}},
    )
    (call,) = assets.calls
    assert call["request_id"] == bulk_request_id("exec-1", "n_tier")
    assert call["tier"] == "offline" and call["storage_class"] is None
    assert call["items"] == [
        {"assetId": "a-1", "representationId": "rep-1"},
        {"assetId": "a-2"},
        {"assetId": "a-3"},
    ]
    assert call["include_derived"] is False and call["dry_run"] is False
    assert out.data["bulk_id"] == "tb-1" and out.data["target_tier"] == "offline"
    assert (out.data["queued"], out.data["already_in_class"], out.data["refused_count"]) == (
        1,
        1,
        0,
    )
    assert_output_matches_manifest(out.data, _MANIFEST, handle="placement")


def test_an_exact_class_overrides_the_tier():
    assets = _Assets()
    _run(_ctx(assets, tier="offline", storage_class="glacier_ir"), {"assetId": "a-1"})
    assert assets.calls[0]["storage_class"] == "GLACIER_IR" and assets.calls[0]["tier"] is None
    assert assets.calls[0]["items"] == [{"assetId": "a-1"}]


def test_the_trigger_asset_is_the_fallback_item():
    assets = _Assets()
    _run(_ctx(assets), {"subject": {"assetId": "a-7", "representationId": "rep-7"}})
    assert assets.calls[0]["items"] == [{"assetId": "a-7", "representationId": "rep-7"}]


def test_refused_items_are_reported_and_optionally_fail_the_step():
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
    out = _run(_ctx(_Assets(result)), {"assetId": "a-1"})
    assert out.data["refused"] == [
        {
            "asset_id": "a-2",
            "representation_id": None,
            "reason": "TIERING_NOT_ENABLED",
            "message": "TIERING_NOT_ENABLED message",
        }
    ]
    assert out.data["refused_count"] == 1
    with pytest.raises(NodePermanentError, match="TIERING_NOT_ENABLED"):
        _run(_ctx(_Assets(result), fail_on_refused=True), {"assetId": "a-1"})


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
