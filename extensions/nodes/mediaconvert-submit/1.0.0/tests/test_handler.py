"""Unit tests for the mediaconvert-submit 2.4.x handler.

2.4.0 adds the ``reframed_video`` output kind and the ``reframe`` block; their
coverage is in ``test_reframe.py``. This module carries the 2.0–2.3 behaviour
forward unchanged except where 2.4.0 reshaped it: ``outputs`` may be empty when
``reframe`` is set, and the completion leg's output schema is now declared on
the ``representations`` handle (it was a copy of the job handle's before).

2.1.0 adds the ``audio_stem`` output kind — audio-only outputs that follow
the audio essence duration (a muxed proxy is conformed to the video track,
so audio that outlives the video is silently truncated; the stem is not).
The audio-stem coverage lives in ``TestAudioStemOutputs`` below.

Covers the acceptance criteria that are testable at the
unit level:

* structured ``outputs[]`` config validation (Pydantic mirror of the
  manifest ``config_schema``)
* one CreateJob with N output groups derived from ``outputs[]``
* ``dry_run`` short-circuit with a structured summary (1.x parity)
* per-output Representation registration on the completion leg
  (one Representation per proxy rendition; the frame sequence as one
  ``frame_sequence`` component), stamped through ``ctx.assets``
* failure classification onto the contract error classes
  (NodeTransientError / NodePermanentError / NodeThrottledError),
  covered per class
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from handler import _classify_mediaconvert_error, handler  # noqa: E402
from job_builder import build_job_settings, build_output_plan  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)
from pydantic import ValidationError  # noqa: E402
from registration import expected_output_uri  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures / fakes
# ---------------------------------------------------------------------------

ABR_CONFIG: dict[str, Any] = {
    "input": {"source_mode": "upstream"},
    "outputs": [
        {
            "kind": "proxy_video",
            "name": "abr_1080p",
            "codec": "H264",
            "rate_control": "QVBR",
            "quality_level": 8,
            "max_height": 1080,
            "max_bitrate_kbps": 5000,
            "container": "MP4",
        },
        {
            "kind": "proxy_video",
            "name": "abr_720p",
            "codec": "H264",
            "max_height": 720,
            "max_bitrate_kbps": 2500,
        },
        {
            "kind": "frame_sequence",
            "name": "frames",
            "format": "JPEG",
            "interval_seconds": 1,
            "width": 320,
        },
    ],
    "acceleration_mode": "PREFERRED",
    "dry_run": False,
}


class FakeAssets:
    """Stub AssetAccessor recording register_representation calls."""

    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self) -> None:
        self.register_calls: list[dict[str, Any]] = []
        self._counter = 0

    def register_representation(self, asset_id: str, **kwargs: Any) -> dict[str, Any]:
        self._counter += 1
        rep_id = f"rep-{self._counter}"
        self.register_calls.append({"asset_id": asset_id, **kwargs})
        return {
            "asset_id": asset_id,
            "representation_id": rep_id,
            "purposes": kwargs.get("purposes", []),
        }


def _make_ctx(config: dict[str, Any] | None = None, assets: Any = None) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-def456",
        execution_id="exec-ghi789",
        correlation_id="corr-jkl012",
        tenant_id="t-abc123",
        node_id="mediaconvert-submit",
        instance_id="n_submit_mc",
        version="2.1.0",
        node_run_id="nr-001",
        config=config or dict(ABR_CONFIG),
        assets=assets,
        logger=logging.getLogger("test-mediaconvert-submit-2"),
        data_bucket="mlake-dev-pipeline-data",
        execution_prefix="executions/t-abc123/pipe-def456/exec-ghi789/",
    )


def _source_input() -> NodeInput:
    return NodeInput(
        data={
            "s3_uri": "s3://source-bucket/videos/input.mp4",
            "asset_id": "asset-42",
            "representation_id": "rep-src",
        }
    )


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


class TestConfigValidation:
    def test_valid_ladder_config_accepted(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        assert len(config.outputs) == 3
        assert len(config.proxy_video_outputs) == 2
        assert len(config.frame_sequence_outputs) == 1

    def test_outputs_required(self):
        """Without a reframe block, a job needs at least one ladder output."""
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(input={"source_mode": "upstream"})

    def test_empty_outputs_rejected(self):
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(input={"source_mode": "upstream"}, outputs=[])

    def test_empty_outputs_allowed_with_reframe(self):
        """2.4.0: the reframe block supplies the outputs."""
        config = MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream"},
            outputs=[],
            reframe={"aspect_ratios": ["9x16"]},
        )
        assert [o.kind for o in config.outputs] == ["reframed_video"]

    def test_more_than_ten_outputs_rejected(self):
        outputs = [{"kind": "proxy_video", "codec": "H264"} for _ in range(11)]
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(input={"source_mode": "upstream"}, outputs=outputs)

    def test_unknown_top_level_field_rejected(self):
        """additionalProperties: false is enforced."""
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(**{**ABR_CONFIG, "video_codec": "H265"})

    def test_proxy_video_requires_codec(self):
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[{"kind": "proxy_video"}],
            )

    def test_frame_sequence_requires_format(self):
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[{"kind": "frame_sequence"}],
            )


# ---------------------------------------------------------------------------
# Job builder: N output groups from outputs[]
# ---------------------------------------------------------------------------


class TestJobBuilder:
    def test_one_output_group_per_ladder_entry(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        plan = build_output_plan("out-bucket", "exec/nodes/n1/mediaconvert", config)

        source = MagicMock()
        source.s3_uri = "s3://source-bucket/videos/input.mp4"

        settings = build_job_settings(source, plan, config, _make_ctx())
        groups = settings["Settings"]["OutputGroups"]

        assert len(groups) == 3
        # Two proxy groups, one frame-capture group, in ladder order.
        assert groups[0]["Outputs"][0]["ContainerSettings"]["Container"] == "MP4"
        assert groups[1]["Outputs"][0]["ContainerSettings"]["Container"] == "MP4"
        codec_2 = groups[2]["Outputs"][0]["VideoDescription"]["CodecSettings"]
        assert codec_2["Codec"] == "FRAME_CAPTURE"

    def test_destinations_are_distinct_per_output(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        plan = build_output_plan("out-bucket", "prefix", config)
        prefixes = [entry["output_prefix"] for entry in plan]
        assert len(set(prefixes)) == len(prefixes)

    def test_heights_follow_ladder(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        plan = build_output_plan("out-bucket", "prefix", config)
        source = MagicMock()
        source.s3_uri = "s3://b/k.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        groups = settings["Settings"]["OutputGroups"]
        assert groups[0]["Outputs"][0]["VideoDescription"]["Height"] == 1080
        assert groups[1]["Outputs"][0]["VideoDescription"]["Height"] == 720

    def test_single_input(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        plan = build_output_plan("out-bucket", "prefix", config)
        source = MagicMock()
        source.s3_uri = "s3://source-bucket/videos/input.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        inputs = settings["Settings"]["Inputs"]
        assert len(inputs) == 1
        assert inputs[0]["FileInput"] == "s3://source-bucket/videos/input.mp4"

    def test_user_metadata_carries_pipeline_context(self):
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        plan = build_output_plan("out-bucket", "prefix", config)
        source = MagicMock()
        source.s3_uri = "s3://b/k.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        assert settings["UserMetadata"]["execution_id"] == "exec-ghi789"
        assert settings["UserMetadata"]["instance_id"] == "n_submit_mc"


# ---------------------------------------------------------------------------
# Deinterlacing + H.264 profile (2.2.0)
# ---------------------------------------------------------------------------

#: The deinterlacer 2.2.0 attaches to every video output group.
_EXPECTED_DEINTERLACER = {
    "Algorithm": "INTERPOLATE",
    "Mode": "DEINTERLACE",
    "Control": "NORMAL",
}


class TestDeinterlacing:
    """2.2.0: every video output deinterlaces interlaced source content.

    2.0.0/2.1.0 set ``InterlaceMode: PROGRESSIVE`` on the encoder but
    attached no deinterlacer, so interlaced sources (MXF/XDCAM/HDV/DV)
    produced comb-artifacted proxies AND comb-artifacted frame grabs —
    and those grabs become the scrub filmstrip and the poster thumbnail.
    """

    def _settings(self, config_dict: dict[str, Any]) -> dict:
        config = MediaConvertSubmitConfigV2(**config_dict)
        plan = build_output_plan("out-bucket", "prefix", config)
        source = MagicMock()
        source.s3_uri = "s3://b/k.mxf"
        return build_job_settings(source, plan, config, _make_ctx())

    def test_every_proxy_output_carries_the_deinterlacer(self):
        groups = self._settings(ABR_CONFIG)["Settings"]["OutputGroups"]
        # ABR_CONFIG's first two entries are proxy_video renditions.
        for group in groups[:2]:
            video = group["Outputs"][0]["VideoDescription"]
            assert video["VideoPreprocessors"]["Deinterlacer"] == _EXPECTED_DEINTERLACER

    def test_frame_capture_output_carries_the_deinterlacer(self):
        groups = self._settings(ABR_CONFIG)["Settings"]["OutputGroups"]
        frames = groups[2]["Outputs"][0]
        assert frames["VideoDescription"]["CodecSettings"]["Codec"] == "FRAME_CAPTURE"
        assert (
            frames["VideoDescription"]["VideoPreprocessors"]["Deinterlacer"]
            == _EXPECTED_DEINTERLACER
        )

    def test_control_is_normal_so_progressive_sources_pass_through(self):
        """``FORCE_ALL_FRAMES`` would degrade genuinely progressive input.

        Progressive content is the overwhelming majority of what the
        platform ingests, so the deinterlacer must be a no-op for it.
        """
        groups = self._settings(ABR_CONFIG)["Settings"]["OutputGroups"]
        for group in groups:
            deinterlacer = group["Outputs"][0]["VideoDescription"]["VideoPreprocessors"][
                "Deinterlacer"
            ]
            assert deinterlacer["Control"] == "NORMAL"

    def test_audio_stem_group_has_no_video_preprocessors(self):
        """An audio-only output has no VideoDescription to attach one to."""
        # Defined inline rather than reusing the module-level STEM_CONFIG,
        # which is declared further down the file.
        groups = self._settings(
            {
                "input": {"source_mode": "upstream"},
                "outputs": [
                    {
                        "kind": "proxy_video",
                        "name": "proxy",
                        "codec": "H264",
                        "max_height": 1080,
                        "max_bitrate_kbps": 8000,
                    },
                    {"kind": "audio_stem", "name": "stem", "audio_codec": "AAC"},
                ],
            }
        )["Settings"]["OutputGroups"]
        stem_group = groups[1]
        assert "VideoDescription" not in stem_group["Outputs"][0]


class TestH264CodecProfile:
    """2.2.0 encodes H.264 as High profile (was Main)."""

    def _codec_settings(self, codec: str) -> dict:
        config = MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream"},
            outputs=[
                {
                    "kind": "proxy_video",
                    "name": "proxy",
                    "codec": codec,
                    "max_height": 1080,
                    "max_bitrate_kbps": 8000,
                }
            ],
        )
        plan = build_output_plan("out-bucket", "prefix", config)
        source = MagicMock()
        source.s3_uri = "s3://b/k.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        return settings["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"][
            "CodecSettings"
        ]

    def test_h264_uses_high_profile(self):
        codec_settings = self._codec_settings("H264")
        assert codec_settings["Codec"] == "H_264"
        assert codec_settings["H264Settings"]["CodecProfile"] == "HIGH"

    def test_h265_profile_is_unchanged(self):
        """H.265 keeps MAIN_MAIN — only the H.264 profile moved."""
        codec_settings = self._codec_settings("H265")
        assert codec_settings["Codec"] == "H_265"
        assert codec_settings["H265Settings"]["CodecProfile"] == "MAIN_MAIN"


# ---------------------------------------------------------------------------
# Dry run (1.x parity)
# ---------------------------------------------------------------------------


class TestDryRun:
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_dry_run_short_circuits_with_summary(self, _snap):
        ctx = _make_ctx({**ABR_CONFIG, "dry_run": True})
        out = handler.__wrapped__(ctx, _source_input())

        assert out.data["job_id"] == "dry-run-mock-job-id"
        assert out.data["metadata"]["dry_run"] is True
        assert out.data["metadata"]["job_settings_valid"] is True
        summary = out.data["metadata"]["output_summary"]
        assert [s["kind"] for s in summary] == [
            "proxy_video",
            "proxy_video",
            "frame_sequence",
        ]

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_dry_run_never_calls_mediaconvert(self, _snap, mock_create):
        ctx = _make_ctx({**ABR_CONFIG, "dry_run": True})
        handler.__wrapped__(ctx, _source_input())
        mock_create.assert_not_called()

    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_presentation_label_key_is_tolerated(self, _snap):
        """Every pipeline body carries a cosmetic ``label`` on node
        configurations; strict config validation must not reject it
        (regression: live default-video-pipeline 1.2.0 executions failed
        with extra_forbidden on ``label``)."""
        ctx = _make_ctx({**ABR_CONFIG, "dry_run": True, "label": "Transcode Proxy + Frames"})
        out = handler.__wrapped__(ctx, _source_input())
        assert out.data["metadata"]["job_settings_valid"] is True


# ---------------------------------------------------------------------------
# Submit leg
# ---------------------------------------------------------------------------


class TestSubmitLeg:
    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_submit_returns_job_handle_with_output_plan(self, _snap, mock_create):
        mock_create.return_value = {
            "Job": {"Id": "job-123", "Arn": "arn:aws:mediaconvert:::jobs/job-123"}
        }
        ctx = _make_ctx()

        out = handler.__wrapped__(ctx, _source_input())

        assert out.data["event_source"] == "aws.mediaconvert"
        assert out.data["job_id"] == "job-123"
        metadata = out.data["metadata"]
        assert metadata["source_asset_id"] == "asset-42"
        assert metadata["source_representation_id"] == "rep-src"
        assert metadata["source_basename"] == "input"
        assert len(metadata["output_plan"]) == 3
        # The plan carries per-output destinations for the completion leg.
        kinds = [e["kind"] for e in metadata["output_plan"]]
        assert kinds == ["proxy_video", "proxy_video", "frame_sequence"]

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_submit_builds_three_output_groups(self, _snap, mock_create):
        mock_create.return_value = {"Job": {"Id": "j", "Arn": "a"}}
        ctx = _make_ctx()
        handler.__wrapped__(ctx, _source_input())

        job_settings = mock_create.call_args.args[0]
        assert len(job_settings["Settings"]["OutputGroups"]) == 3


# ---------------------------------------------------------------------------
# Error classification (per contract class)
# ---------------------------------------------------------------------------


def _client_error(code: str, status: int) -> Exception:
    exc = Exception(f"{code} occurred")
    exc.response = {  # type: ignore[attr-defined]
        "Error": {"Code": code},
        "ResponseMetadata": {"HTTPStatusCode": status},
    }
    return exc


class TestErrorClassification:
    def test_throttle_maps_to_node_throttled(self):
        error = _classify_mediaconvert_error(_client_error("TooManyRequestsException", 429))
        assert isinstance(error, NodeThrottledError)

    def test_config_rejection_maps_to_node_permanent(self):
        error = _classify_mediaconvert_error(_client_error("BadRequestException", 400))
        assert isinstance(error, NodePermanentError)

    def test_service_error_maps_to_node_transient(self):
        error = _classify_mediaconvert_error(_client_error("InternalServerErrorException", 500))
        assert isinstance(error, NodeTransientError)

    def test_connection_failure_maps_to_node_transient(self):
        error = _classify_mediaconvert_error(ConnectionError("reset"))
        assert isinstance(error, NodeTransientError)

    def test_unknown_error_defaults_to_transient(self):
        error = _classify_mediaconvert_error(Exception("mystery"))
        assert isinstance(error, NodeTransientError)

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
    def test_handler_raises_classified_error(self, _snap, mock_create):
        mock_create.side_effect = _client_error("BadRequestException", 400)
        ctx = _make_ctx()
        with pytest.raises(NodePermanentError):
            handler.__wrapped__(ctx, _source_input())


# ---------------------------------------------------------------------------
# Completion leg: per-output Representations
# ---------------------------------------------------------------------------


def _completion_input(assets_plan: list[dict[str, Any]]) -> NodeInput:
    return NodeInput(
        data={
            "job_handle": {
                "event_source": "aws.mediaconvert",
                "job_id": "job-123",
                "metadata": {
                    "source_asset_id": "asset-42",
                    "source_representation_id": "rep-src",
                    "source_basename": "input",
                    "output_plan": assets_plan,
                },
            },
            "terminal_status": "COMPLETE",
            "output_paths": {},
        }
    )


def _plan_for(config_dict: dict[str, Any]) -> list[dict[str, Any]]:
    config = MediaConvertSubmitConfigV2(**config_dict)
    return build_output_plan(
        "mlake-dev-pipeline-data",
        "executions/t-abc123/pipe-def456/exec-ghi789/nodes/n_submit_mc/mediaconvert",
        config,
    )


class TestCompletionLeg:
    def test_each_proxy_registers_own_representation(self):
        assets = FakeAssets()
        ctx = _make_ctx(assets=assets)
        plan = _plan_for(ABR_CONFIG)

        out = handler.__wrapped__(ctx, _completion_input(plan))

        # 2 proxy renditions + 1 frame sequence = 3 Representations.
        assert len(assets.register_calls) == 3
        assert out.data["representation_count"] == 3
        assert out.data["asset_id"] == "asset-42"

        proxy_calls = [c for c in assets.register_calls if c["structure"] == "single_file"]
        assert len(proxy_calls) == 2
        for call in proxy_calls:
            assert call["purposes"] == ["proxy/viewing"]
            assert call["derived_from"] == {"representationId": "rep-src"}
            assert call["components"][0]["kind"] == "video"
            # Root-addressed (2.7.1): MediaConvert writes to the pipeline working bucket.
            assert call["components"][0]["locations"][0]["rootId"] == "managed:pipeline-data"

    def test_frame_sequence_registers_one_component(self):
        assets = FakeAssets()
        ctx = _make_ctx(assets=assets)
        plan = _plan_for(ABR_CONFIG)

        handler.__wrapped__(ctx, _completion_input(plan))

        frame_calls = [c for c in assets.register_calls if c["structure"] == "frame_sequence"]
        assert len(frame_calls) == 1
        components = frame_calls[0]["components"]
        assert len(components) == 1
        assert components[0]["kind"] == "frame_sequence"

    def test_representation_ids_surface_on_output(self):
        assets = FakeAssets()
        ctx = _make_ctx(assets=assets)
        plan = _plan_for(ABR_CONFIG)

        out = handler.__wrapped__(ctx, _completion_input(plan))

        rep_ids = [r["representation_id"] for r in out.data["representations"]]
        assert rep_ids == ["rep-1", "rep-2", "rep-3"]
        # No bare {url} outputs: every entry has structured fields.
        for rep in out.data["representations"]:
            assert set(rep.keys()) >= {
                "index",
                "kind",
                "name",
                "uri",
                "representation_id",
                "purposes",
            }

    def test_actual_output_paths_win_over_expected(self):
        assets = FakeAssets()
        ctx = _make_ctx(assets=assets)
        plan = _plan_for(ABR_CONFIG)
        actual = f"s3://{plan[0]['output_bucket']}/{plan[0]['output_prefix']}input_abr_1080p.mp4"

        node_input = _completion_input(plan)
        node_input.data["output_paths"] = {"proxy_uri": actual}
        handler.__wrapped__(ctx, node_input)

        location = assets.register_calls[0]["components"][0]["locations"][0]
        assert location["key"] == actual.split("/", 3)[3]

    def test_failed_terminal_status_raises_permanent(self):
        ctx = _make_ctx(assets=FakeAssets())
        node_input = _completion_input(_plan_for(ABR_CONFIG))
        node_input.data["terminal_status"] = "ERROR"

        with pytest.raises(NodePermanentError):
            handler.__wrapped__(ctx, node_input)

    def test_missing_output_plan_raises_permanent(self):
        ctx = _make_ctx(assets=FakeAssets())
        node_input = _completion_input([])

        with pytest.raises(NodePermanentError):
            handler.__wrapped__(ctx, node_input)

    def test_missing_asset_id_raises_permanent(self):
        ctx = _make_ctx(assets=FakeAssets())
        node_input = _completion_input(_plan_for(ABR_CONFIG))
        node_input.data["job_handle"]["metadata"]["source_asset_id"] = ""

        with pytest.raises(NodePermanentError):
            handler.__wrapped__(ctx, node_input)


# ---------------------------------------------------------------------------
# Expected output URI computation
# ---------------------------------------------------------------------------


class TestExpectedOutputUri:
    def test_proxy_uri_includes_basename_and_modifier(self):
        plan = _plan_for(ABR_CONFIG)
        uri = expected_output_uri(plan[0], "input")
        assert uri.startswith("s3://mlake-dev-pipeline-data/")
        assert uri.endswith("input_abr_1080p.mp4")

    def test_frame_sequence_uri_is_prefix(self):
        plan = _plan_for(ABR_CONFIG)
        uri = expected_output_uri(plan[2], "input")
        assert uri.endswith("/")


# ---------------------------------------------------------------------------
# audio_stem output kind (2.1.0)
# ---------------------------------------------------------------------------


STEM_CONFIG: dict[str, Any] = {
    "input": {"source_mode": "upstream"},
    "outputs": [
        {
            "kind": "proxy_video",
            "name": "proxy",
            "codec": "H265",
            "max_height": 1080,
            "max_bitrate_kbps": 5000,
        },
        {
            "kind": "audio_stem",
            "name": "stem",
            "audio_codec": "AAC",
            "audio_bitrate_kbps": 128,
            "audio_channels": 2,
            "audio_sample_rate": 48000,
        },
    ],
    "acceleration_mode": "PREFERRED",
    "dry_run": False,
}


class TestAudioStemOutputs:
    """The audio-only output kind (job settings, plan, registration).

    Note: MediaConvert conforms every output of a job to the job's video
    timeline — these tests cover the request/registration shapes, not any
    duration guarantee (see the AudioStemOutput caveat in config_model).
    """

    def test_audio_stem_config_accepted_with_defaults(self):
        config = MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream"},
            outputs=[{"kind": "audio_stem", "name": "stem"}],
        )
        stem = config.audio_stem_outputs[0]
        assert stem.audio_codec == "AAC"
        assert stem.audio_bitrate_kbps == 128
        assert stem.audio_channels == 2
        assert stem.audio_sample_rate == 48000

    def test_audio_stem_rejects_opus(self):
        # MediaConvert cannot put OPUS in MP4 or RAW, so the stem model
        # must reject it even though proxy_video offers it.
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[{"kind": "audio_stem", "audio_codec": "OPUS"}],
            )

    def test_audio_stem_rejects_video_fields(self):
        # extra="forbid": video knobs make no sense on an audio-only output.
        with pytest.raises(ValidationError):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[{"kind": "audio_stem", "codec": "H264"}],
            )

    def test_plan_entry_carries_container_and_audio_params(self):
        plan = _plan_for(STEM_CONFIG)
        stem_entry = plan[1]
        assert stem_entry["kind"] == "audio_stem"
        assert stem_entry["container"] == "MP4"
        assert stem_entry["audio_codec"] == "AAC"
        assert stem_entry["audio_bitrate_kbps"] == 128
        # Own destination prefix — never shared with the proxy's.
        assert stem_entry["output_prefix"] != plan[0]["output_prefix"]

    def test_stem_output_group_has_no_video_description(self):
        """The whole point: no VideoDescription, so MediaConvert conforms
        the output to the AUDIO essence duration instead of the video's."""
        config = MediaConvertSubmitConfigV2(**STEM_CONFIG)
        plan = _plan_for(STEM_CONFIG)
        source = MagicMock()
        source.s3_uri = "s3://source-bucket/videos/input.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        stem_group = settings["Settings"]["OutputGroups"][1]
        stem_output = stem_group["Outputs"][0]
        assert "VideoDescription" not in stem_output
        assert stem_output["AudioDescriptions"][0]["CodecSettings"]["Codec"] == "AAC"
        # AAC ships in MP4 with faststart, mirroring the proxy container.
        assert stem_output["ContainerSettings"]["Container"] == "MP4"
        assert (
            stem_output["ContainerSettings"]["Mp4Settings"]["MoovPlacement"]
            == "PROGRESSIVE_DOWNLOAD"
        )

    def test_mp3_stem_uses_raw_container(self):
        config_dict = {
            "input": {"source_mode": "upstream"},
            "outputs": [{"kind": "audio_stem", "name": "stem", "audio_codec": "MP3"}],
        }
        config = MediaConvertSubmitConfigV2(**config_dict)
        plan = _plan_for(config_dict)
        source = MagicMock()
        source.s3_uri = "s3://source-bucket/videos/input.mp4"
        settings = build_job_settings(source, plan, config, _make_ctx())
        stem_output = settings["Settings"]["OutputGroups"][0]["Outputs"][0]
        assert stem_output["ContainerSettings"] == {"Container": "RAW"}
        assert plan[0]["container"] == "RAW"

    def test_expected_uri_extension_follows_container(self):
        plan = _plan_for(STEM_CONFIG)
        uri = expected_output_uri(plan[1], "input")
        assert uri.endswith("input_stem.mp4")

        mp3_plan = _plan_for(
            {
                "input": {"source_mode": "upstream"},
                "outputs": [{"kind": "audio_stem", "name": "stem", "audio_codec": "MP3"}],
            }
        )
        assert expected_output_uri(mp3_plan[0], "input").endswith("input_stem.mp3")

    def test_completion_registers_stem_as_stem_audio_purpose(self):
        assets = FakeAssets()
        ctx = _make_ctx(config=dict(STEM_CONFIG), assets=assets)
        plan = _plan_for(STEM_CONFIG)
        out = handler.__wrapped__(ctx, _completion_input(plan))

        assert out.data["representation_count"] == 2
        stem_calls = [c for c in assets.register_calls if c["purposes"] == ["stem/audio"]]
        assert len(stem_calls) == 1
        component = stem_calls[0]["components"][0]
        assert component["kind"] == "audio"
        assert component["format"] == "MP4"
        assert stem_calls[0]["technical"]["mediaType"] == "audio"
        assert stem_calls[0]["technical"]["codec"] == "AAC"
        # Lineage still points at the source representation.
        assert stem_calls[0]["derived_from"] == {"representationId": "rep-src"}

    @patch("handler._write_request_snapshot", return_value="s3://snap")
    def test_dry_run_summary_includes_stem(self, _snap):
        ctx = _make_ctx(config={**STEM_CONFIG, "dry_run": True})
        out = handler.__wrapped__(ctx, _source_input())
        kinds = [o["kind"] for o in out.data["metadata"]["output_summary"]]
        assert kinds == ["proxy_video", "audio_stem"]


# ---------------------------------------------------------------------------
# input.pad_video (2.1.0) — PadVideo=BLACK input padding
# ---------------------------------------------------------------------------


class TestPadVideo:
    """`input.pad_video` maps to MediaConvert Input.VideoSelector.PadVideo.

    Every output of a job is conformed to the job's video timeline, so a
    source whose audio outlives its video is truncated at the video end in
    ALL outputs. PadVideo=BLACK synthesizes black frames so the timeline —
    and with it the muxed proxy — carries the complete program.
    """

    def _settings(self, config_dict: dict[str, Any]) -> dict:
        config = MediaConvertSubmitConfigV2(**config_dict)
        plan = _plan_for(config_dict)
        source = MagicMock()
        source.s3_uri = "s3://source-bucket/videos/input.mp4"
        return build_job_settings(source, plan, config, _make_ctx())

    def test_pad_video_true_emits_black_pad(self):
        settings = self._settings(
            {**STEM_CONFIG, "input": {"source_mode": "upstream", "pad_video": True}}
        )
        selector = settings["Settings"]["Inputs"][0]["VideoSelector"]
        assert selector == {"PadVideo": "BLACK"}

    def test_pad_video_rejects_frame_sequence_in_same_job(self):
        """MediaConvert rejects the whole job when a padded input feeds a
        frame-capture group (it cannot carry the required audio output) —
        observed live failing every ingest. The config model catches it at
        design time instead."""
        with pytest.raises(ValidationError, match="frame_sequence"):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream", "pad_video": True},
                outputs=[
                    {"kind": "proxy_video", "codec": "H265"},
                    {"kind": "frame_sequence", "format": "JPEG"},
                ],
            )

    def test_pad_video_allows_proxy_only_and_stem_jobs(self):
        # Padded proxy-only job — the template's chain A shape.
        MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream", "pad_video": True},
            outputs=[{"kind": "proxy_video", "codec": "H265"}],
        )
        # Padded proxy + audio stem — every group carries audio, valid.
        MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream", "pad_video": True},
            outputs=[
                {"kind": "proxy_video", "codec": "H265"},
                {"kind": "audio_stem"},
            ],
        )
        # Frames job with a carrier video — the template's chain B shape
        # (MediaConvert rejects jobs whose only outputs are frame captures).
        MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream", "pad_video": False},
            outputs=[
                {
                    "kind": "proxy_video",
                    "name": "carrier",
                    "codec": "H264",
                    "max_height": 240,
                    "max_bitrate_kbps": 500,
                },
                {"kind": "frame_sequence", "format": "JPEG"},
            ],
        )

    def test_frames_only_job_rejected(self):
        """MediaConvert rejects jobs whose only outputs are frame captures
        ('You must include at least one output that has full video') —
        verified live. Caught at design time instead."""
        with pytest.raises(ValidationError, match="at least one proxy_video"):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[{"kind": "frame_sequence", "format": "JPEG"}],
            )
        # An audio stem does NOT satisfy the full-video requirement either.
        with pytest.raises(ValidationError, match="at least one proxy_video"):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                outputs=[
                    {"kind": "frame_sequence", "format": "JPEG"},
                    {"kind": "audio_stem"},
                ],
            )

    def test_pad_video_false_omits_the_setting(self):
        """DISABLED is the MediaConvert default — emit nothing rather than an
        explicit DISABLED so the request stays byte-identical to 2.0.0 jobs."""
        settings = self._settings(
            {**STEM_CONFIG, "input": {"source_mode": "upstream", "pad_video": False}}
        )
        assert settings["Settings"]["Inputs"][0]["VideoSelector"] == {}

    def test_pad_video_defaults_off(self):
        # ABR_CONFIG predates the knob — 2.0.0-shaped configs are unchanged.
        settings = self._settings(dict(ABR_CONFIG))
        assert settings["Settings"]["Inputs"][0]["VideoSelector"] == {}
        config = MediaConvertSubmitConfigV2(**ABR_CONFIG)
        assert config.input.pad_video is False


# ---------------------------------------------------------------------------
# Video-only sources (no audio stream) — 2.1.0 fix
#
# A job that references audio on a video-only input fails outright
# ("You set Pad video to Black (BLACK), but did not specify an Audio
# selector with audio"). Silent clips and screen recordings are normal
# content, so the job must adapt, not fail.
# ---------------------------------------------------------------------------

STEM_CONFIG: dict[str, Any] = {
    "input": {"source_mode": "upstream", "pad_video": True},
    "outputs": [
        {
            "kind": "proxy_video",
            "name": "proxy",
            "codec": "H264",
            "max_height": 720,
            "max_bitrate_kbps": 2500,
        },
        {
            "kind": "audio_stem",
            "name": "stem",
            "audio_codec": "AAC",
        },
    ],
    "acceleration_mode": "PREFERRED",
    "dry_run": False,
}


class TestSourceHasAudio:
    def test_media_info_with_audio(self):
        from handler import source_has_audio

        assert source_has_audio({"technical": {"audio": [{"format": "AAC"}]}})
        assert source_has_audio({"general": {"audio_track_count": 1}})

    def test_media_info_without_audio(self):
        from handler import source_has_audio

        assert not source_has_audio({"technical": {"audio": []}})
        assert not source_has_audio({"technical": {"general": {"audio_track_count": 0}}})
        assert not source_has_audio({"audio": [], "general": {"audio_track_count": 0}})

    def test_unknown_payload_assumes_audio(self):
        """Only an explicit 'no audio' may change the job — never missing
        metadata (pipelines that submit without media-info upstream)."""
        from handler import source_has_audio

        assert source_has_audio({})
        assert source_has_audio({"detail": {"uri": "s3://b/k.mp4"}})


class TestVideoOnlyJobBuild:
    def _settings(self, config_dict: dict[str, Any], *, has_audio: bool):
        config = MediaConvertSubmitConfigV2(**config_dict)
        plan = build_output_plan("out-bucket", "prefix", config, has_audio=has_audio)
        source = MagicMock()
        source.s3_uri = "s3://b/silent.mp4"
        return (
            build_job_settings(source, plan, config, _make_ctx(), has_audio=has_audio),
            plan,
        )

    def test_no_audio_drops_audio_from_input_and_outputs(self):
        settings, _ = self._settings(STEM_CONFIG, has_audio=False)
        input_block = settings["Settings"]["Inputs"][0]
        assert "AudioSelectors" not in input_block
        assert "PadVideo" not in input_block["VideoSelector"]
        for group in settings["Settings"]["OutputGroups"]:
            for output in group["Outputs"]:
                assert "AudioDescriptions" not in output

    def test_no_audio_skips_audio_stem_output_group(self):
        settings, plan = self._settings(STEM_CONFIG, has_audio=False)
        groups = settings["Settings"]["OutputGroups"]
        assert len(groups) == 1, "only the proxy group survives"
        assert groups[0]["Name"].startswith("Proxy")
        # The plan keeps the stem entry (index alignment) but marks it.
        assert plan[1]["kind"] == "audio_stem"
        assert plan[1]["skipped"] == "no_audio_stream"
        assert "skipped" not in plan[0]

    def test_with_audio_is_unchanged(self):
        settings, plan = self._settings(STEM_CONFIG, has_audio=True)
        input_block = settings["Settings"]["Inputs"][0]
        assert input_block["AudioSelectors"]["Audio Selector 1"] == {"DefaultSelection": "DEFAULT"}
        assert input_block["VideoSelector"]["PadVideo"] == "BLACK"
        groups = settings["Settings"]["OutputGroups"]
        assert len(groups) == 2
        assert groups[0]["Outputs"][0]["AudioDescriptions"]
        assert all("skipped" not in entry for entry in plan)

    def test_registration_skips_marked_entries(self):
        from registration import register_output_representations

        assets = FakeAssets()
        ctx = _make_ctx(dict(STEM_CONFIG), assets=assets)
        config = MediaConvertSubmitConfigV2(**STEM_CONFIG)
        plan = build_output_plan("out-bucket", "prefix", config, has_audio=False)

        registered = register_output_representations(
            ctx,
            output_plan=plan,
            source_asset_id="asset-1",
            source_representation_id="rep-src",
            source_basename="silent",
            actual_output_paths=[],
        )

        # Only the proxy registered; no junk audio_stem representation.
        assert len(registered) == 1
        assert registered[0]["kind"] == "proxy_video"
        assert len(assets.register_calls) == 1
        assert assets.register_calls[0]["purposes"] == ["proxy/viewing"]


# ---------------------------------------------------------------------------
# The declared output_schema holds against the real handler (both directions)
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@patch("handler._create_job")
@patch("handler._write_request_snapshot", return_value="s3://b/snap.json")
def test_the_declaration_matches_the_handler(_snap, mock_create):
    mock_create.return_value = {
        "Job": {"Id": "job-123", "Arn": "arn:aws:mediaconvert:::jobs/job-123"}
    }
    out = handler.__wrapped__(_make_ctx(), _source_input())
    assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle", label="submit")


def test_the_completion_declaration_matches_the_handler():
    """The completion leg's shape is declared on the ``representations`` handle."""
    assets = FakeAssets()
    plan = _plan_for(ABR_CONFIG)
    out = handler.__wrapped__(_make_ctx(ABR_CONFIG, assets=assets), _completion_input(plan))
    assert_output_matches_manifest(
        out.data,
        _MANIFEST,
        handle="representations",
        label="completion",
        # A proxy/frames job has no reframed outputs and was not clipped.
        absent_ok=[
            "outputs[].uri",
            "outputs[].aspect_ratio",
            "outputs[].width",
            "outputs[].height",
            "outputs[].framing",
            "outputs[].framing_label",
            "outputs[].crop",
            "outputs[].codec",
            "outputs[].content_type",
            "clip",
        ],
    )
