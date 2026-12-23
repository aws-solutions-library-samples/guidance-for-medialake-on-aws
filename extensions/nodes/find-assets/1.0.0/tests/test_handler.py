"""find-assets 1.0.0 — what each lookup mode asks, and how the answers are reported."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _ctx(assets, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_find",
        correlation_id="c1",
        node_id="find-assets",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-find-assets"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = assets
    return ctx


def _run(assets, **config):
    out = h.handler.__wrapped__(_ctx(assets, **config), NodeInput(data={}))
    port = out.routing_key
    assert_output_matches_manifest(out.data, _MANIFEST, handle=port)
    return out


def _refused(status, code):
    return ServiceRefusedError("refused", status_code=status, code=code, details={})


class TestChecksum:
    def test_a_hit_passes_the_representation_through(self):
        assets = MagicMock()
        assets.find_by_checksum.return_value = {
            "assetId": "a1",
            "representationId": "r1",
            "componentId": "c1",
        }
        out = _run(assets, mode="checksum", checksums=["abc="])
        assert out.routing_key == "found"
        assert out.data["items"] == [{"asset_id": "a1", "representation_id": "r1"}]
        assert out.data["missing"] == [] and out.data["pending_review"] == []
        assets.find_by_checksum.assert_called_once_with("abc=", algorithm="CRC64NVME")

    def test_a_404_is_missing_and_routes_to_not_found(self):
        assets = MagicMock()
        assets.find_by_checksum.return_value = None
        out = _run(assets, mode="checksum", checksums=["abc="])
        assert out.routing_key == "not_found"
        assert out.data["items"] == []
        assert out.data["missing"] == [{"mode": "checksum", "value": "abc="}]

    def test_several_values_keep_the_hits_and_list_the_misses(self):
        answers = {"v1": {"assetId": "a1", "representationId": "r1"}, "v2": None}
        answers["v3"] = {"assetId": "a3", "representationId": "r3"}
        assets = MagicMock()
        assets.find_by_checksum.side_effect = lambda value, algorithm: answers[value]
        out = _run(assets, mode="checksum", checksums="v1\nv2\nv3\nv1")
        assert [i["asset_id"] for i in out.data["items"]] == ["a1", "a3"]
        assert [m["value"] for m in out.data["missing"]] == ["v2"]
        assert out.routing_key == "found"
        assert assets.find_by_checksum.call_count == 3  # the repeat is one lookup

    def test_only_crc64nvme_is_accepted(self):
        with pytest.raises(NodePermanentError, match="CRC64NVME"):
            _run(MagicMock(), mode="checksum", checksums=["x"], algorithm="SHA256")

    def test_no_values_set_fails(self):
        with pytest.raises(NodePermanentError, match="No checksums"):
            _run(MagicMock(), mode="checksum")

    def test_a_given_but_empty_list_finds_nothing(self):
        assets = MagicMock()
        out = _run(assets, mode="checksum", checksums=[])
        assert out.data["items"] == [] and out.routing_key == "not_found"
        assets.find_by_checksum.assert_not_called()


class TestLocation:
    def test_a_hit(self):
        assets = MagicMock()
        assets.find_by_location.return_value = {
            "assetId": "a1",
            "representationId": "r1",
            "locationId": "l1",
        }
        out = _run(assets, mode="location", root_id="root-1", key="in/a.mov")
        assert out.data["items"] == [{"asset_id": "a1", "representation_id": "r1"}]
        assets.find_by_location.assert_called_once_with("root-1", "in/a.mov")

    def test_a_404(self):
        assets = MagicMock()
        assets.find_by_location.return_value = None
        out = _run(assets, mode="location", root_id="root-1", key="in/a.mov")
        assert out.routing_key == "not_found"
        assert out.data["missing"][0]["root_id"] == "root-1"

    def test_a_quarantined_duplicate_is_pending_review_not_found(self):
        assets = MagicMock()
        assets.find_by_location.return_value = {
            "assetId": None,
            "pendingReview": True,
            "candidateId": "cand-9",
        }
        out = _run(assets, mode="location", root_id="root-1", key="in/a.mov")
        assert out.routing_key == "not_found"
        assert out.data["items"] == [] and out.data["missing"] == []
        assert out.data["pending_review"] == [
            {"root_id": "root-1", "key": "in/a.mov", "candidate_id": "cand-9"}
        ]

    def test_an_unknown_root_fails_with_the_service_refusal(self):
        assets = MagicMock()
        assets.find_by_location.side_effect = _refused(422, "INVALID_LOCATION")
        with pytest.raises(ServiceRefusedError) as err:
            _run(assets, mode="location", root_id="nope", key="k")
        assert err.value.status_code == 422

    def test_root_and_key_are_both_needed(self):
        with pytest.raises(NodePermanentError, match="root_id and key"):
            _run(MagicMock(), mode="location", root_id="r", key="")


class TestIdentifier:
    def test_a_hit_returns_every_asset_that_carries_the_value(self):
        assets = MagicMock()
        assets.find_by_identifier.return_value = ["a1", "a2"]
        out = _run(assets, mode="identifier", identifier_scope="reel", identifiers=["A001"])
        assert out.data["items"] == [{"asset_id": "a1"}, {"asset_id": "a2"}]
        assets.find_by_identifier.assert_called_once_with("reel", "A001")

    def test_a_404_and_an_empty_answer_are_both_missing(self):
        answers = {"A001": None, "A002": [], "A003": ["a3"]}
        assets = MagicMock()
        assets.find_by_identifier.side_effect = lambda scope, value: answers[value]
        out = _run(
            assets, mode="identifier", identifier_scope="reel", identifiers=["A001", "A002", "A003"]
        )
        assert [m["value"] for m in out.data["missing"]] == ["A001", "A002"]
        assert out.data["items"] == [{"asset_id": "a3"}]
        assert out.routing_key == "found"

    def test_the_scope_is_needed(self):
        with pytest.raises(NodePermanentError, match="identifier_scope"):
            _run(MagicMock(), mode="identifier", identifiers=["A"])


class TestFailWhenMissing:
    def test_a_missing_value_fails_the_step_even_beside_hits(self):
        assets = MagicMock()
        assets.find_by_checksum.side_effect = lambda value, algorithm: (
            {"assetId": "a1", "representationId": "r1"} if value == "ok" else None
        )
        with pytest.raises(NodePermanentError, match="1 lookup.*gone"):
            _run(assets, mode="checksum", checksums=["ok", "gone"], fail_when_missing=True)

    def test_a_pending_review_counts_as_missing(self):
        assets = MagicMock()
        assets.find_by_location.return_value = {"assetId": None, "pendingReview": True}
        with pytest.raises(NodePermanentError, match="pending review"):
            _run(assets, mode="location", root_id="r", key="k", fail_when_missing=True)

    def test_everything_found_passes(self):
        assets = MagicMock()
        assets.find_by_checksum.return_value = {"assetId": "a1", "representationId": "r1"}
        assert _run(assets, mode="checksum", checksums=["ok"], fail_when_missing=True).data["items"]


def test_an_unknown_mode_fails():
    with pytest.raises(NodePermanentError, match="mode"):
        _run(MagicMock(), mode="name")


def test_a_service_refusal_is_not_swallowed():
    assets = MagicMock()
    assets.find_by_checksum.side_effect = ServiceRefusedError(
        "x", status_code=403, code="FORBIDDEN", details={}
    )
    with pytest.raises(ServiceRefusedError):
        _run(assets, mode="checksum", checksums=["a"])
