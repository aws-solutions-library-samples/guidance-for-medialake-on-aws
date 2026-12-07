"""Rendering a crop plan by reference (2.7.0), by name and unsaved (2.8.0)."""

from __future__ import annotations

import os
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from crop_plan_ref import crop_lane_namespace, framing_from_lane_rows, plan_name_slug  # noqa: E402
from handler import handler  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)


def _row(start_ms: int, x: int, source: str = "manual") -> dict[str, Any]:
    return {
        "startMs": start_ms,
        "payload": {
            "cropX": x,
            "cropY": 0,
            "cropWidth": 608,
            "cropHeight": 1080,
            "sourceWidth": 1920,
            "sourceHeight": 1080,
            "cropSource": source,
        },
    }


class TestFraming:
    def test_rows_become_an_ordered_plan(self) -> None:
        framing = framing_from_lane_rows([_row(2000, 100), _row(0, 0)], aspect_ratio="9x16")
        assert framing["kind"] == "crop_plan" and framing["source"] == "manual"
        assert [b["t_ms"] for b in framing["boxes"]] == [0, 2000]
        assert (framing["source_width"], framing["source_height"]) == (1920, 1080)
        assert framing["aspect_ratio"] == "9x16"

    def test_an_unedited_inference_plan_uses_smart_crop(self) -> None:
        rows = [_row(0, 0, "inference"), _row(2000, 100, "inference")]
        assert framing_from_lane_rows(rows, aspect_ratio="9x16") == {"kind": "smart_crop"}

    def test_smart_crop_can_be_declined(self) -> None:
        rows = [_row(0, 0, "inference")]
        framing = framing_from_lane_rows(rows, aspect_ratio="9x16", smart_crop_when_unedited=False)
        assert framing["kind"] == "crop_plan" and framing["source"] == "inference"

    def test_a_landscape_inference_plan_keeps_its_boxes(self) -> None:
        row = _row(0, 0, "inference")
        row["payload"].update(cropWidth=1920, cropHeight=1080)
        assert framing_from_lane_rows([row], aspect_ratio="16x9")["kind"] == "crop_plan"

    def test_any_person_edit_renders_the_boxes(self) -> None:
        rows = [_row(0, 0, "inference"), _row(2000, 100, "adjusted")]
        assert framing_from_lane_rows(rows, aspect_ratio="9x16")["source"] == "adjusted"

    def test_empty_or_broken_plans_are_refused(self) -> None:
        with pytest.raises(ValueError, match="no spans"):
            framing_from_lane_rows([], aspect_ratio="9x16")
        bad = _row(0, 0)
        del bad["payload"]["cropX"]
        with pytest.raises(ValueError, match="cropX"):
            framing_from_lane_rows([bad], aspect_ratio="9x16")
        other = _row(2000, 0)
        other["payload"]["sourceWidth"] = 3840
        with pytest.raises(ValueError, match="source sizes"):
            framing_from_lane_rows([_row(0, 0), other], aspect_ratio="9x16")

    @pytest.mark.parametrize(
        ("ratio", "ns"),
        [
            ("9x16", "reframe.crop.9x16"),
            ("1.91x1", "reframe.crop.1_91x1"),
            ("10:14", "reframe.crop.5x7"),
        ],
    )
    def test_lane_namespace(self, ratio: str, ns: str) -> None:
        assert crop_lane_namespace(ratio) == ns


def _ctx(config: dict[str, Any], rows: list[dict] | Exception) -> NodeContext:
    assets = MagicMock()
    if isinstance(rows, Exception):
        assets.list_segments.side_effect = rows
    else:
        assets.list_segments.return_value = rows
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p1",
        execution_id="e1",
        instance_id="n_submit",
        correlation_id="c1",
        node_id="mediaconvert-submit",
        version="2.7.0",
        node_run_id="nr-1",
        config=config,
        data_bucket="data",
        execution_prefix="executions/default/p1/e1/",
        logger=None,
        s3=None,
    )
    ctx.assets = assets
    return ctx


def _input() -> NodeInput:
    return NodeInput(
        data={
            "asset_id": "asset-42",
            "source_uri": "s3://ingest/clip.mp4",
            "technical": {"video": [{"width": 1920, "height": 1080, "frameRate": 25}]},
        }
    )


def _config(ref: Any) -> dict[str, Any]:
    return {
        "input": {"source_mode": "upstream"},
        "outputs": [],
        "reframe": {
            "aspect_ratios": ["9x16", "1x1"],
            "framing": "center_crop",
            "crop_plan_ref": ref,
        },
    }


class TestHandler:
    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_reads_the_pinned_version_and_renders_only_its_ratio(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        ctx = _ctx(_config({"aspect_ratio": "9x16", "version": 4}), [_row(0, 0), _row(2000, 656)])
        out = handler.__wrapped__(ctx, _input())
        ctx.assets.list_segments.assert_called_once_with("asset-42", "reframe.crop.9x16", version=4)
        (base,) = mock_create.call_args.args[0]["Settings"]["Inputs"]
        assert base["Crop"]["X"] == 0 and len(base["VideoOverlays"]) == 1
        plan = out.data["metadata"]["output_plan"]
        assert [e["aspect_ratio"] for e in plan] == ["9x16"]

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_a_json_string_reference_is_accepted(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        ctx = _ctx(_config('{"aspect_ratio": "9x16", "version": 2}'), [_row(0, 0, "inference")])
        handler.__wrapped__(ctx, _input())
        video = mock_create.call_args.args[0]["Settings"]["OutputGroups"][0]["Outputs"][0]
        assert video["VideoDescription"]["ScalingBehavior"] == "SMART_CROP"

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_an_empty_reference_renders_the_ratios_as_configured(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        ctx = _ctx(_config(None), [])
        out = handler.__wrapped__(ctx, _input())
        ctx.assets.list_segments.assert_not_called()
        assert [e["aspect_ratio"] for e in out.data["metadata"]["output_plan"]] == ["9x16", "1x1"]

    @patch("handler._create_job")
    def test_a_missing_version_is_permanent(self, mock_create) -> None:
        ctx = _ctx(_config({"aspect_ratio": "9x16", "version": 9}), [])
        with pytest.raises(NodePermanentError, match="does not exist"):
            handler.__wrapped__(ctx, _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_a_read_failure_is_transient(self, mock_create) -> None:
        ctx = _ctx(_config({"aspect_ratio": "9x16", "version": 1}), RuntimeError("status 503"))
        with pytest.raises(NodeTransientError, match="503"):
            handler.__wrapped__(ctx, _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_a_bad_reference_is_permanent(self, mock_create) -> None:
        ctx = _ctx(_config({"aspect_ratio": "9x16"}), [])
        with pytest.raises(NodePermanentError, match="crop_plan_ref"):
            handler.__wrapped__(ctx, _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_a_named_plan_reads_its_own_lane(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        ref = {"aspect_ratio": "9:16", "plan_name": "TikTok Hero", "version": 3}
        ctx = _ctx(_config(ref), [_row(0, 0), _row(2000, 656)])
        out = handler.__wrapped__(ctx, _input())
        ctx.assets.list_segments.assert_called_once_with(
            "asset-42", "reframe.crop.9x16.tiktok-hero", version=3
        )
        (entry,) = out.data["metadata"]["output_plan"]
        assert entry["framing"]["plan_namespace"] == "reframe.crop.9x16.tiktok-hero"
        assert entry["framing"]["plan_name"] == "TikTok Hero"
        assert entry["framing"]["plan_version"] == 3

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_unsaved_spans_render_without_reading_the_lane(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        ref = {"aspect_ratio": "9x16", "plan_name": "Reels", "spans": [_row(0, 0), _row(2000, 656)]}
        ctx = _ctx(_config(ref), RuntimeError("must not be read"))
        out = handler.__wrapped__(ctx, _input())
        ctx.assets.list_segments.assert_not_called()
        (base,) = mock_create.call_args.args[0]["Settings"]["Inputs"]
        assert base["Crop"]["X"] == 0 and len(base["VideoOverlays"]) == 1
        (entry,) = out.data["metadata"]["output_plan"]
        assert entry["aspect_ratio"] == "9x16"
        assert entry["framing"]["plan_version"] is None
        assert entry["framing"]["plan_namespace"] == "reframe.crop.9x16.reels"

    @pytest.mark.parametrize(
        "ref",
        [
            {"aspect_ratio": "9x16", "version": 1, "spans": [_row(0, 0)]},
            {"aspect_ratio": "9x16", "spans": []},
            {"aspect_ratio": "9x16", "plan_name": "!!!", "version": 1},
        ],
    )
    @patch("handler._create_job")
    def test_an_ambiguous_or_empty_plan_is_permanent(self, mock_create, ref) -> None:
        ctx = _ctx(_config(ref), [])
        with pytest.raises(NodePermanentError, match="crop_plan_ref"):
            handler.__wrapped__(ctx, _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_unsaved_spans_with_a_missing_box_field_are_permanent(self, mock_create) -> None:
        row = _row(0, 0)
        del row["payload"]["cropX"]
        ctx = _ctx(_config({"aspect_ratio": "9x16", "spans": [row]}), [])
        with pytest.raises(NodePermanentError, match="Unsaved crop plan"):
            handler.__wrapped__(ctx, _input())
        mock_create.assert_not_called()


class TestPlanNames:
    @pytest.mark.parametrize(
        ("name", "namespace"),
        [
            (None, "reframe.crop.9x16"),
            ("", "reframe.crop.9x16"),
            ("TikTok Hero", "reframe.crop.9x16.tiktok-hero"),
            ("Reels / Stories #2", "reframe.crop.9x16.reels-stories-2"),
        ],
    )
    def test_the_lane_matches_the_schema_service_rule(self, name, namespace) -> None:
        assert crop_lane_namespace("9:16", name) == namespace

    def test_a_preset_decimal_key_keeps_its_underscore(self) -> None:
        assert crop_lane_namespace("1.91:1", "Banner") == "reframe.crop.1_91x1.banner"

    def test_a_name_with_no_letter_or_digit_is_refused(self) -> None:
        with pytest.raises(ValueError, match="letter or digit"):
            plan_name_slug("—")
