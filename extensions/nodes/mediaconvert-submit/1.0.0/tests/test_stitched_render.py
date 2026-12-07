"""Multi-span crop plans render in one job (mediaconvert-submit 2.6.0).

Each box holds from its ``t_ms`` until the next box, so the spans are contiguous by
construction. The job has ONE input whose ``Crop`` is the first span; every later span
is a cropped video overlay of the same file, so audio is never cut; the output only
resizes. A plan's crop applies to
every output, so a multi-span plan is the job's only output.
"""

from __future__ import annotations

import os
import sys
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from handler import handler, source_frame_rate  # noqa: E402
from job_builder import frame_timecode  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from reframe import MAX_PLAN_SPANS, CropPlan, plan_spans  # noqa: E402


def _box(t_ms: int, x: int = 656) -> dict[str, Any]:
    """A 9:16 box on a 1920x1080 source."""
    return {"t_ms": t_ms, "x": x, "y": 0, "width": 608, "height": 1080}


def _plan(*starts: int, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "crop_plan",
        "boxes": [_box(t, x=100 * i) for i, t in enumerate(starts)],
        **extra,
    }


def _config(framing: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {
        "input": {"source_mode": "upstream"},
        "outputs": [],
        "reframe": {"aspect_ratios": ["9x16"], "framing": framing},
        **top,
    }


class TestCropPlanModel:
    def test_boxes_must_strictly_increase(self) -> None:
        with pytest.raises(ValidationError, match="strictly increasing"):
            CropPlan.model_validate(_plan(0, 5000, 5000))

    def test_source_size_comes_as_a_pair(self) -> None:
        with pytest.raises(ValidationError, match="together"):
            CropPlan.model_validate(_plan(0, source_width=1920))

    def test_at_most_100_spans(self) -> None:
        CropPlan.model_validate(_plan(*range(0, MAX_PLAN_SPANS * 100, 100)))
        with pytest.raises(ValidationError):
            CropPlan.model_validate(_plan(*range(0, (MAX_PLAN_SPANS + 1) * 100, 100)))

    def test_adjusted_is_a_source(self) -> None:
        assert CropPlan.model_validate(_plan(0, source="adjusted")).source == "adjusted"


class TestPlanSpans:
    def test_spans_tile_the_whole_file_with_an_open_end(self) -> None:
        spans = plan_spans(
            CropPlan.model_validate(_plan(0, 2000, 5000)),
            window_start_ms=0,
            window_end_ms=None,
            frame_rate=25,
        )
        assert [(s["start_frame"], s["end_frame"]) for s in spans] == [
            (0, 50),
            (50, 125),
            (125, None),
        ]
        assert [s["crop"]["X"] for s in spans] == [0, 100, 200]

    def test_a_segment_window_clips_and_drops_boxes_outside_it(self) -> None:
        spans = plan_spans(
            CropPlan.model_validate(_plan(0, 2000, 5000, 9000)),
            window_start_ms=3000,
            window_end_ms=8000,
            frame_rate=25,
        )
        # The 2000 ms box covers the window start; 9000 ms is past the end.
        assert [(s["t_ms"], s["start_frame"], s["end_frame"]) for s in spans] == [
            (2000, 75, 125),
            (5000, 125, 200),
        ]

    def test_the_first_box_must_cover_the_start(self) -> None:
        with pytest.raises(ValueError, match="first box must cover the start"):
            plan_spans(
                CropPlan.model_validate(_plan(1000, 2000)),
                window_start_ms=0,
                window_end_ms=None,
                frame_rate=25,
            )

    def test_a_span_shorter_than_a_frame_is_refused(self) -> None:
        with pytest.raises(ValueError, match="shorter than one frame"):
            plan_spans(
                CropPlan.model_validate(_plan(0, 1000, 1010)),
                window_start_ms=0,
                window_end_ms=None,
                frame_rate=25,
            )

    def test_ntsc_rates_use_the_actual_rate(self) -> None:
        # 10 s at 29.97 is frame 299.7 -> 300; at a nominal 30 it would also be 300,
        # but an hour in (3_600_000 ms) the two differ by 108 frames.
        spans = plan_spans(
            CropPlan.model_validate(_plan(0, 3_600_000)),
            window_start_ms=0,
            window_end_ms=None,
            frame_rate=29.97,
        )
        assert spans[0]["end_frame"] == 107892

    @given(
        st.lists(st.integers(1, 600_000), min_size=1, max_size=40, unique=True),
        st.sampled_from([23.976, 24, 25, 29.97, 30, 50, 59.94, 60]),
    )
    @settings(max_examples=200, deadline=None)
    def test_spans_never_overlap_or_leave_a_gap(self, cuts: list[int], rate: float) -> None:
        starts = [0, *sorted(cuts)]
        plan = CropPlan.model_validate(_plan(*starts))
        try:
            spans = plan_spans(plan, window_start_ms=0, window_end_ms=700_000, frame_rate=rate)
        except ValueError:
            return  # two cuts inside one frame: refused, never mis-cut
        assert spans[0]["start_frame"] == 0
        for a, b in zip(spans, spans[1:], strict=False):
            assert a["end_frame"] == b["start_frame"]
            assert a["end_frame"] > a["start_frame"]


class TestConfig:
    def test_a_multi_span_plan_must_render_alone(self) -> None:
        cfg = _config(_plan(0, 2000))
        cfg["reframe"]["aspect_ratios"] = ["9x16", "1x1"]
        cfg["reframe"]["framing"]["aspect_ratio"] = "9x16"
        with pytest.raises(ValidationError, match="renders as its own job"):
            MediaConvertSubmitConfigV2.model_validate(cfg)

    def test_stitching_refuses_explicit_acceleration(self) -> None:
        with pytest.raises(ValidationError, match="accelerated"):
            MediaConvertSubmitConfigV2.model_validate(
                _config(_plan(0, 2000), acceleration_mode="ENABLED")
            )

    def test_stitching_downgrades_preferred_acceleration(self) -> None:
        cfg = MediaConvertSubmitConfigV2.model_validate(
            _config(_plan(0, 2000), acceleration_mode="PREFERRED")
        )
        assert cfg.effective_acceleration_mode == "DISABLED"

    def test_every_box_must_have_the_shape(self) -> None:
        framing = _plan(0, 2000)
        framing["boxes"][1]["width"] = 1080
        with pytest.raises(ValidationError, match="box 2"):
            MediaConvertSubmitConfigV2.model_validate(_config(framing))

    def test_a_single_box_plan_is_not_stitched(self) -> None:
        cfg = MediaConvertSubmitConfigV2.model_validate(_config(_plan(0)))
        assert cfg.stitched_plan_output is None


class TestTimecode:
    @pytest.mark.parametrize(
        ("frame", "rate", "tc"),
        [
            (0, 25, "00:00:00:00"),
            (49, 25, "00:00:01:24"),
            (90_000, 25, "01:00:00:00"),
            (30, 29.97, "00:00:01:00"),
        ],
    )
    def test_frame_timecode(self, frame: int, rate: float, tc: str) -> None:
        assert frame_timecode(frame, rate) == tc

    def test_source_frame_rate_reads_media_info(self) -> None:
        assert source_frame_rate({"technical": {"video": [{"frameRate": "29.97"}]}}) == 29.97
        assert source_frame_rate({}) is None


def _ctx(config: dict[str, Any]) -> NodeContext:
    return NodeContext(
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


def _input(width: int = 1920, height: int = 1080, rate: Any = 25) -> NodeInput:
    track: dict[str, Any] = {"width": width, "height": height, "codec": "AVC"}
    if rate is not None:
        track["frameRate"] = rate
    return NodeInput(
        data={
            "asset_id": "asset-42",
            "source_uri": "s3://ingest/clip.mp4",
            "technical": {"video": [track], "audio": [{"codec": "AAC"}]},
        }
    )


class TestHandler:
    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_three_spans_build_one_input_and_two_overlays(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        out = handler.__wrapped__(_ctx(_config(_plan(0, 2000, 5000))), _input())
        settings_ = mock_create.call_args.args[0]["Settings"]
        (base,) = settings_["Inputs"]
        assert base["FileInput"] == "s3://ingest/clip.mp4"
        assert base["Crop"] == {"X": 0, "Y": 0, "Width": 608, "Height": 1080}
        assert "InputClippings" not in base and "AudioSelectors" in base
        overlays = base["VideoOverlays"]
        assert [o["Input"]["InputClippings"] for o in overlays] == [
            [{"StartTimecode": "00:00:02:00", "EndTimecode": "00:00:04:24"}],
            [{"StartTimecode": "00:00:05:00"}],
        ]
        assert [(o["StartTimecode"], o.get("EndTimecode")) for o in overlays] == [
            ("00:00:02:00", "00:00:04:24"),
            ("00:00:05:00", None),
        ]
        assert [o["Crop"]["X"] for o in overlays] == [100, 200]
        assert all(o["Input"]["FileInput"] == "s3://ingest/clip.mp4" for o in overlays)
        assert all(o["Playback"] == "ONCE" for o in overlays)
        assert all(
            o["InitialPosition"]
            == {"XPosition": 0, "YPosition": 0, "Width": 608, "Height": 1080, "Unit": "PIXELS"}
            for o in overlays
        )
        video = settings_["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert "Crop" not in video and video["ScalingBehavior"] == "DEFAULT"
        assert (video["Width"], video["Height"]) == (1080, 1920)
        assert mock_create.call_args.args[0]["AccelerationSettings"] == {"Mode": "DISABLED"}
        plan = out.data["metadata"]["output_plan"][0]
        assert plan["stitched"] is True and len(plan["spans"]) == 3

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_a_segment_clips_the_base_and_keeps_source_timecodes(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        clip = {
            "start_ms": 3000,
            "end_ms": 8000,
            "frame_rate": 25,
            "start_timecode": "00:00:03:00",
            "end_timecode": "00:00:07:24",
        }
        with patch("handler._resolve_clip", return_value=clip):
            handler.__wrapped__(_ctx(_config(_plan(0, 2000, 5000, 9000))), _input())
        (base,) = mock_create.call_args.args[0]["Settings"]["Inputs"]
        assert base["InputClippings"] == [
            {"StartTimecode": "00:00:03:00", "EndTimecode": "00:00:07:24"}
        ]
        assert base["Crop"]["X"] == 100  # the 2000 ms box covers the window start
        (overlay,) = base["VideoOverlays"]
        assert (overlay["StartTimecode"], overlay["EndTimecode"]) == ("00:00:05:00", "00:00:07:24")

    @patch("handler._create_job")
    def test_a_plan_for_another_source_size_is_refused(self, mock_create) -> None:
        framing = _plan(0, 2000, source_width=3840, source_height=2160)
        with pytest.raises(NodePermanentError, match="3840x2160"):
            handler.__wrapped__(_ctx(_config(framing)), _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_a_box_outside_the_source_names_the_box(self, mock_create) -> None:
        framing = _plan(0, 2000)
        framing["boxes"][1]["x"] = 1500
        with pytest.raises(NodePermanentError, match="box 2"):
            handler.__wrapped__(_ctx(_config(framing)), _input())
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_no_frame_rate_is_refused(self, mock_create) -> None:
        with pytest.raises(NodePermanentError, match="frame rate"):
            handler.__wrapped__(_ctx(_config(_plan(0, 2000))), _input(rate=None))
        mock_create.assert_not_called()

    @patch("handler._create_job")
    def test_no_dimensions_is_refused(self, mock_create) -> None:
        bare = NodeInput(data={"asset_id": "a", "source_uri": "s3://ingest/x.mp4"})
        with pytest.raises(NodePermanentError, match="source dimensions"):
            handler.__wrapped__(_ctx(_config(_plan(0, 2000))), bare)
        mock_create.assert_not_called()

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_one_box_still_builds_the_2_4_job(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        handler.__wrapped__(_ctx(_config(_plan(0))), _input())
        settings_ = mock_create.call_args.args[0]["Settings"]
        assert len(settings_["Inputs"]) == 1 and "Crop" not in settings_["Inputs"][0]
        video = settings_["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert video["Crop"] == {"X": 0, "Y": 0, "Width": 608, "Height": 1080}
