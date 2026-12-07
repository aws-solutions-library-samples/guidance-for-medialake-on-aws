"""mediaconvert-submit 2.3.0: clip the job to an asset-segment subject.

* ``clip_timecodes`` rounds the window outward to frame boundaries.
* With ``input.clip_to_subject_segment`` and a time-range subject, the job input carries
  ``InputClippings``; a whole-asset subject and the flag off leave the input untouched.
* The frame rate comes from config or the source's recorded MediaInfo; with neither,
  or for a page/region segment, the node refuses rather than transcoding the whole file.
* ``register_outputs: false`` reports the written files on the completion leg and
  registers nothing.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest
from config_model import MediaConvertSubmitConfigV2
from handler import handler
from job_builder import build_output_plan, clip_timecodes
from medialake_node_core.assets import ResolvedComponent, ResolvedSubject
from node_middleware import NodeContext, NodeInput, NodePermanentError

CLIP_CONFIG: dict[str, Any] = {
    "input": {"source_mode": "asset_service", "clip_to_subject_segment": True},
    "outputs": [{"kind": "proxy_video", "name": "clip", "codec": "H264", "max_height": 720}],
    "register_outputs": False,
}


def _segment(start_ms: int, dur_ms: int) -> dict:
    return {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": start_ms, "rate": 1000},
            "duration": {"value": dur_ms, "rate": 1000},
        },
    }


def _subject(segment: dict | None) -> ResolvedSubject:
    return ResolvedSubject(
        asset_id="asset-42",
        representation_id="rep-src",
        purpose="source/original",
        purpose_requested=["source/original"],
        structure="single_file",
        components=[
            ResolvedComponent(
                component_id="c1", role="primary", kind="video", uri="s3://src/in/input.mp4"
            )
        ],
        primary_component_id="c1",
        segment=segment,
    )


class FakeAssets:
    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self, frame_rate: str | None = "25") -> None:
        self.frame_rate = frame_rate
        self.register_calls: list[dict] = []

    def list_representations(self, asset_id: str) -> list[dict]:
        video = [{"frameRate": self.frame_rate}] if self.frame_rate else []
        return [{"representationId": "rep-src", "technical": {"video": video}}]

    def register_representation(self, asset_id: str, **kwargs: Any) -> dict:
        self.register_calls.append(kwargs)
        return {"asset_id": asset_id, "representation_id": "r", "purposes": []}


def _ctx(config: dict, subject: ResolvedSubject | None, assets: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="mediaconvert-submit",
        instance_id="n_clip",
        version="2.3.0",
        node_run_id="nr-1",
        config=config,
        assets=assets,
        logger=logging.getLogger("test-mc-clip"),
        data_bucket="pipeline-data",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    ctx.subject = subject
    return ctx


def _submit(config: dict, subject: ResolvedSubject | None, assets: Any = None) -> dict:
    with (
        patch("handler._create_job", return_value={"Job": {"Id": "job-1", "Arn": "a"}}) as create,
        patch("handler._write_request_snapshot", return_value="s3://b/snap.json"),
    ):
        out = handler.__wrapped__(_ctx(config, subject, assets or FakeAssets()), NodeInput(data={}))
    return {"settings": create.call_args.args[0], "out": out.data}


class TestClipTimecodes:
    def test_rounds_outward_to_frames(self):
        clip = clip_timecodes(7340, 10449, 25)
        # Start frame 183 is included. EndTimecode is inclusive, so the final
        # included frame is ceil(10.449 * 25) - 1 = 261 (00:00:10:11).
        assert clip["start_timecode"] == "00:00:07:08"
        assert clip["end_timecode"] == "00:00:10:11"

    def test_an_exact_end_boundary_does_not_include_the_next_frame(self):
        clip = clip_timecodes(1000, 2000, 25)
        assert clip["start_timecode"] == "00:00:01:00"
        assert clip["end_timecode"] == "00:00:01:24"

    def test_fractional_rate_uses_actual_frames_not_nominal_elapsed_frames(self):
        clip = clip_timecodes(3_723_000, 3_724_000, 29.97)
        # At real 29.97 fps the intended start is frame 111578, whose non-drop
        # label is 01:01:59:08. 01:02:03:00 would be frame 111690, 3.7s late.
        assert clip["start_timecode"] == "01:01:59:08"
        assert clip["end_timecode"] == "01:02:00:08"

    def test_empty_window_is_refused(self):
        with pytest.raises(ValueError):
            clip_timecodes(5000, 5000, 25)


class TestSegmentClipping:
    def test_a_time_range_subject_clips_the_input(self):
        result = _submit(CLIP_CONFIG, _subject(_segment(7340, 3109)))
        job_input = result["settings"]["Settings"]["Inputs"][0]
        assert job_input["InputClippings"] == [
            {"StartTimecode": "00:00:07:08", "EndTimecode": "00:00:10:11"}
        ]
        assert job_input["TimecodeSource"] == "ZEROBASED"
        meta = result["out"]["metadata"]
        assert meta["clip"]["start_ms"] == 7340 and meta["register_outputs"] is False

    def test_a_whole_asset_subject_is_not_clipped(self):
        result = _submit(CLIP_CONFIG, _subject(None))
        assert "InputClippings" not in result["settings"]["Settings"]["Inputs"][0]

    def test_clipping_off_ignores_the_segment(self):
        config = {**CLIP_CONFIG, "input": {"source_mode": "asset_service"}}
        result = _submit(config, _subject(_segment(7340, 3109)))
        assert "InputClippings" not in result["settings"]["Settings"]["Inputs"][0]

    def test_configured_frame_rate_wins(self):
        config = {**CLIP_CONFIG, "input": {**CLIP_CONFIG["input"], "clip_frame_rate": 50}}
        result = _submit(config, _subject(_segment(1000, 1000)), FakeAssets(frame_rate=None))
        clip = result["settings"]["Settings"]["Inputs"][0]["InputClippings"][0]
        assert clip == {"StartTimecode": "00:00:01:00", "EndTimecode": "00:00:01:49"}

    def test_unknown_frame_rate_is_refused(self):
        with pytest.raises(NodePermanentError, match="frame rate"):
            _submit(CLIP_CONFIG, _subject(_segment(0, 1000)), FakeAssets(frame_rate=None))

    def test_a_region_segment_is_refused(self):
        region = {"kind": "region", "box": {"x": 0, "y": 0, "width": 0.5, "height": 0.5}}
        with pytest.raises(NodePermanentError, match="time-range"):
            _submit(CLIP_CONFIG, _subject(region))


class TestRegisterOutputs:
    def _completion(self, register: bool | None) -> NodeInput:
        config = MediaConvertSubmitConfigV2(**CLIP_CONFIG)
        plan = build_output_plan("pipeline-data", "executions/x/nodes/n_clip/mediaconvert", config)
        metadata: dict[str, Any] = {
            "source_asset_id": "asset-42",
            "source_representation_id": "rep-src",
            "source_basename": "input",
            "output_plan": plan,
            "clip": {"start_ms": 7340, "end_ms": 10449},
        }
        if register is not None:
            metadata["register_outputs"] = register
        return NodeInput(
            data={
                "job_handle": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-1",
                    "metadata": metadata,
                },
                "terminal_status": "COMPLETE",
                "output_paths": {},
            }
        )

    def test_off_reports_files_and_registers_nothing(self):
        assets = FakeAssets()
        out = handler.__wrapped__(
            _ctx(CLIP_CONFIG, None, assets), self._completion(register=False)
        ).data
        assert assets.register_calls == []
        assert out["representation_count"] == 0
        assert out["clip"] == {"start_ms": 7340, "end_ms": 10449}

    def test_an_older_handle_without_the_flag_still_registers(self):
        assets = FakeAssets()
        handler.__wrapped__(_ctx(CLIP_CONFIG, None, assets), self._completion(register=None))
        assert len(assets.register_calls) == 1
