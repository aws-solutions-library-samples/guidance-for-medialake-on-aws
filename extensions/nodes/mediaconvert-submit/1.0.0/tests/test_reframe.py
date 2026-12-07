"""2.4.0 reframing tests: catalog, framing union, expansion, geometry, job settings.

What a reframed output must do that a proxy never did: fix BOTH dimensions to a
catalog ratio, choose a ``ScalingBehavior`` (or an explicit ``Crop``) from the
framing, refuse the combinations MediaConvert refuses (smart crop on landscape,
smart crop + accelerated transcoding), and come back from the completion leg as
a structured record instead of a registered representation.
"""

from __future__ import annotations

import os
import sys
from fractions import Fraction
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2, ReframedVideoOutput  # noqa: E402
from handler import handler, source_dimensions  # noqa: E402
from job_builder import build_job_settings, build_output_plan  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from reframe import (  # noqa: E402
    ASPECT_RATIO_KEYS,
    ASPECT_RATIOS,
    SMART_CROP_REGIONS,
    CropPlan,
    ReframeBlock,
    coerce_framing,
    crop_rectangle,
    expand_reframe,
    framing_label,
    smart_crop_allowed,
    target_size,
)
from registration import describe_reframed_outputs  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _S3:
    client = None

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://data/exec/nodes/{instance_id}/{name}"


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
        s3=_S3(),
    )


def _source_input(width: int = 1920, height: int = 1080, rotation: str = "") -> NodeInput:
    track: dict[str, Any] = {"width": width, "height": height, "codec": "AVC"}
    if rotation:
        track["rotation"] = rotation
    return NodeInput(
        data={
            "asset_id": "asset-42",
            "representation_id": "rep-src",
            "source_uri": "s3://ingest/clips/match.mp4",
            "technical": {
                "general": {"audio_track_count": 1, "frame_rate": 25.0},
                "video": [track],
                "audio": [{"codec": "AAC"}],
            },
        }
    )


def _reframe_config(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "input": {"source_mode": "upstream"},
        "outputs": [],
        "reframe": {
            "aspect_ratios": ["9x16", "1x1"],
            "framing": "center_crop",
            "resolution": "1080",
        },
    }
    cfg.update(overrides)
    return cfg


def _plan_and_settings(cfg: dict[str, Any], dims: tuple[int, int] | None = (1920, 1080)):
    config = MediaConvertSubmitConfigV2(**cfg)
    plan = build_output_plan(
        "data", "executions/e1/nodes/n/mediaconvert", config, source_dimensions=dims
    )
    settings_ = build_job_settings(
        type("S", (), {"s3_uri": "s3://ingest/x.mp4", "bucket": "ingest", "key": "x.mp4"})(),
        plan,
        config,
        _ctx(cfg),
    )
    return config, plan, settings_


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


class TestCatalog:
    def test_seven_standard_ratios(self):
        assert set(ASPECT_RATIO_KEYS) == {"9x16", "4x5", "3x4", "1x1", "2x3", "16x9", "1.91x1"}

    def test_sizes_are_even_and_match_their_ratio(self):
        for spec in ASPECT_RATIOS.values():
            assert spec.width_1080 % 2 == 0 and spec.height_1080 % 2 == 0, spec.key
            actual = Fraction(spec.width_1080, spec.height_1080)
            # 1.91:1 is a marketing ratio; 1200x628 is the platform size, not exact.
            tolerance = Fraction(1, 50) if spec.key == "1.91x1" else Fraction(1, 500)
            assert abs(actual - spec.ratio) <= tolerance, spec.key

    def test_every_ratio_names_a_platform(self):
        for spec in ASPECT_RATIOS.values():
            assert spec.platforms, spec.key

    def test_smart_crop_only_for_vertical_or_square(self):
        assert {k for k in ASPECT_RATIO_KEYS if smart_crop_allowed(k)} == {
            "9x16",
            "4x5",
            "3x4",
            "1x1",
            "2x3",
        }
        assert not smart_crop_allowed("16x9")
        assert not smart_crop_allowed("nope")


# ---------------------------------------------------------------------------
# Framing union + reframe block
# ---------------------------------------------------------------------------


class TestFraming:
    def test_string_spelling_coerces_to_object(self):
        assert coerce_framing("center_crop") == {"kind": "center_crop"}
        assert coerce_framing("anchored_crop:left") == {"kind": "anchored_crop", "anchor": "left"}
        assert coerce_framing({"kind": "letterbox"}) == {"kind": "letterbox"}

    def test_anchored_crop_needs_an_anchor(self):
        with pytest.raises(ValidationError):
            ReframeBlock(aspect_ratios=["9x16"], framing={"kind": "anchored_crop"})

    def test_labels(self):
        block = ReframeBlock(aspect_ratios=["9x16"], framing="anchored_crop:right")
        assert framing_label(block.framing) == "anchored_crop:right"
        plan = ReframeBlock(
            aspect_ratios=["9x16"],
            framing={"kind": "crop_plan", "source": "inference", "boxes": [_box()]},
        )
        assert framing_label(plan.framing) == "crop_plan:inference"

    def test_crop_plan_one_box_accepted(self):
        block = ReframeBlock(
            aspect_ratios=["9x16"], framing={"kind": "crop_plan", "boxes": [_box()]}
        )
        assert isinstance(block.framing, CropPlan)

    def test_crop_plan_multi_box_is_accepted_since_2_6_0(self):
        block = ReframeBlock(
            aspect_ratios=["9x16"],
            framing={"kind": "crop_plan", "boxes": [_box(), _box(t_ms=5000)]},
        )
        assert block.framing.is_multi_span

    def test_crop_plan_box_must_have_the_target_shape(self):
        # A 16:9 box asked to be a 9:16 output would be padded, not cropped. The check
        # runs where the output's ratio is known: on the expanded output.
        with pytest.raises(ValidationError, match="does not have the 9x16 shape"):
            MediaConvertSubmitConfigV2(
                input={"source_mode": "upstream"},
                reframe={
                    "aspect_ratios": ["9x16"],
                    "framing": {"kind": "crop_plan", "boxes": [_box(width=1920, height=1080)]},
                },
            )
        # Even-rounding tolerance: 606x1080 is 9:16 within a pixel.
        MediaConvertSubmitConfigV2(
            input={"source_mode": "upstream"},
            reframe={
                "aspect_ratios": ["9x16"],
                "framing": {"kind": "crop_plan", "boxes": [_box(width=606, height=1080)]},
            },
        )

    def test_crop_plan_for_one_ratio_leaves_the_others_centre_cropped(self):
        block = ReframeBlock(
            aspect_ratios=["9x16", "1x1"],
            framing={"kind": "crop_plan", "boxes": [_box()], "aspect_ratio": "9x16"},
        )
        outs = expand_reframe(block)
        assert outs[0]["framing"]["kind"] == "crop_plan"
        assert outs[1]["framing"] == {"kind": "center_crop"}
        # And the expanded config validates: the plan never meets the wrong output.
        config = MediaConvertSubmitConfigV2(input={"source_mode": "upstream"}, reframe=block)
        assert [o.framing.kind for o in config.reframed_video_outputs] == [
            "crop_plan",
            "center_crop",
        ]

    def test_crop_plan_needs_one_ratio_or_a_named_one(self):
        with pytest.raises(ValidationError, match="exactly one selected"):
            ReframeBlock(
                aspect_ratios=["9x16", "1x1"], framing={"kind": "crop_plan", "boxes": [_box()]}
            )
        block = ReframeBlock(
            aspect_ratios=["9x16", "1x1"],
            framing={"kind": "crop_plan", "boxes": [_box()], "aspect_ratio": "9x16"},
        )
        assert block.framing.aspect_ratio == "9x16"
        with pytest.raises(ValidationError, match="not among"):
            ReframeBlock(
                aspect_ratios=["1x1"],
                framing={"kind": "crop_plan", "boxes": [_box()], "aspect_ratio": "9x16"},
            )

    def test_smart_crop_on_landscape_refused(self):
        with pytest.raises(ValidationError, match="vertical or square"):
            ReframeBlock(aspect_ratios=["9x16", "16x9"], framing="smart_crop")
        with pytest.raises(ValidationError, match="vertical or square"):
            ReframedVideoOutput(aspect_ratio="16x9", framing="smart_crop")

    def test_unknown_ratio_lists_the_known_ones(self):
        with pytest.raises(ValidationError, match="9x16"):
            ReframeBlock(aspect_ratios=["vertical"])

    def test_single_string_and_duplicates(self):
        block = ReframeBlock(aspect_ratios="9x16, 1x1, 9x16")
        assert block.aspect_ratios == ["9x16", "1x1"]


def _box(**kw: Any) -> dict[str, Any]:
    return {"t_ms": 0, "x": 420, "y": 0, "width": 608, "height": 1080, **kw}


class TestExpansion:
    def test_one_output_per_ratio_in_selection_order(self):
        block = ReframeBlock(aspect_ratios=["1x1", "9x16"], framing="letterbox", resolution="720")
        outs = expand_reframe(block)
        assert [o["aspect_ratio"] for o in outs] == ["1x1", "9x16"]
        assert [o["name"] for o in outs] == ["social_1x1", "social_9x16"]
        assert all(o["framing"] == {"kind": "letterbox"} and o["resolution"] == "720" for o in outs)

    def test_block_appends_to_an_explicit_ladder(self):
        cfg = _reframe_config(outputs=[{"kind": "proxy_video", "name": "proxy", "codec": "H264"}])
        config = MediaConvertSubmitConfigV2(**cfg)
        assert [o.kind for o in config.outputs] == [
            "proxy_video",
            "reframed_video",
            "reframed_video",
        ]
        assert config.reframe is not None

    def test_cap_applies_after_expansion(self):
        cfg = _reframe_config(
            outputs=[{"kind": "proxy_video", "codec": "H264"}] * 4,
            reframe={"aspect_ratios": list(ASPECT_RATIO_KEYS)},  # 4 + 7 = 11
        )
        with pytest.raises(ValidationError, match="at most 10"):
            MediaConvertSubmitConfigV2(**cfg)

    def test_dotted_ratio_makes_a_safe_name(self):
        outs = expand_reframe(ReframeBlock(aspect_ratios=["1.91x1"]))
        assert outs[0]["name"] == "social_1_91x1"

    def test_frame_sequence_satisfied_by_a_reframed_output(self):
        cfg = _reframe_config(
            outputs=[{"kind": "frame_sequence", "name": "frames", "format": "JPEG"}],
            reframe={"aspect_ratios": ["1x1"]},
        )
        config = MediaConvertSubmitConfigV2(**cfg)
        assert config.frame_sequence_outputs and config.reframed_video_outputs


class TestAcceleration:
    def test_smart_crop_downgrades_preferred(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "smart_crop"})
        config = MediaConvertSubmitConfigV2(**cfg)
        assert config.acceleration_mode == "PREFERRED"
        assert config.effective_acceleration_mode == "DISABLED"

    def test_smart_crop_refuses_enabled(self):
        cfg = _reframe_config(
            reframe={"aspect_ratios": ["9x16"], "framing": "smart_crop"},
            acceleration_mode="ENABLED",
        )
        with pytest.raises(ValidationError, match="incompatible"):
            MediaConvertSubmitConfigV2(**cfg)

    def test_without_smart_crop_acceleration_is_untouched(self):
        config = MediaConvertSubmitConfigV2(**_reframe_config(acceleration_mode="ENABLED"))
        assert config.effective_acceleration_mode == "ENABLED"


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


class TestGeometry:
    @pytest.mark.parametrize(
        ("ratio", "res", "expected"),
        [
            ("9x16", "1080", (1080, 1920)),
            ("9x16", "720", (720, 1280)),
            ("1x1", "720", (720, 720)),
            ("16x9", "1080", (1920, 1080)),
            ("16x9", "720", (1280, 720)),
            ("4x5", "1080", (1080, 1350)),
            ("1.91x1", "1080", (1200, 628)),
        ],
    )
    def test_target_size_classes(self, ratio, res, expected):
        assert target_size(ratio, res) == expected

    def test_source_resolution_fits_without_upscaling(self):
        # A 1920x1080 source → the biggest 9:16 that fits is 606x1080 → even 606.
        assert target_size("9x16", "source", source_width=1920, source_height=1080) == (606, 1080)
        # A 4K source → 2160x2160 square.
        assert target_size("1x1", "source", source_width=3840, source_height=2160) == (2160, 2160)
        # A portrait phone source → 16:9 is width-bound.
        assert target_size("16x9", "source", source_width=1080, source_height=1920) == (1080, 606)

    def test_source_resolution_without_dimensions_falls_back(self):
        assert target_size("9x16", "source") == (1080, 1920)

    @pytest.mark.parametrize(
        ("anchor", "expected"),
        [
            ("left", {"X": 0, "Y": 0, "Width": 606, "Height": 1080}),
            ("right", {"X": 1314, "Y": 0, "Width": 606, "Height": 1080}),
            (
                "top",
                {"X": 656, "Y": 0, "Width": 606, "Height": 1080},
            ),  # vertical anchor on a wide source == centre
        ],
    )
    def test_crop_rectangle_landscape_to_vertical(self, anchor, expected):
        assert crop_rectangle(1920, 1080, "9x16", anchor) == expected

    def test_crop_rectangle_portrait_to_landscape(self):
        assert crop_rectangle(1080, 1920, "16x9", "top") == {
            "X": 0,
            "Y": 0,
            "Width": 1080,
            "Height": 606,
        }
        bottom = crop_rectangle(1080, 1920, "16x9", "bottom")
        assert bottom["Y"] + bottom["Height"] <= 1920 and bottom["Y"] == 1314

    def test_crop_rectangle_rejects_bad_source(self):
        with pytest.raises(ValueError):
            crop_rectangle(0, 1080, "9x16", "left")

    @settings(max_examples=200, deadline=None)
    @given(
        width=st.integers(min_value=64, max_value=8192),
        height=st.integers(min_value=64, max_value=8192),
        ratio=st.sampled_from(ASPECT_RATIO_KEYS),
        anchor=st.sampled_from(["left", "right", "top", "bottom", "center"]),
    )
    def test_crop_rectangle_invariants(self, width, height, ratio, anchor):
        crop = crop_rectangle(width, height, ratio, anchor)
        assert crop["X"] >= 0 and crop["Y"] >= 0
        assert crop["X"] + crop["Width"] <= width
        assert crop["Y"] + crop["Height"] <= height
        assert all(v % 2 == 0 for v in crop.values())
        # Within two pixels of the target ratio (even-rounding on both axes).
        target = ASPECT_RATIOS[ratio].ratio
        assert abs(Fraction(crop["Width"], crop["Height"]) - target) <= Fraction(
            4, min(crop["Width"], crop["Height"])
        )

    @settings(max_examples=100, deadline=None)
    @given(
        width=st.integers(min_value=64, max_value=8192),
        height=st.integers(min_value=64, max_value=8192),
        ratio=st.sampled_from(ASPECT_RATIO_KEYS),
    )
    def test_source_size_never_upscales(self, width, height, ratio):
        w, h = target_size(ratio, "source", source_width=width, source_height=height)
        assert w <= width and h <= height and w % 2 == 0 and h % 2 == 0 and w > 0 and h > 0


class TestSourceDimensions:
    def test_reads_media_info_shape(self):
        assert source_dimensions(_source_input().data) == (1920, 1080)

    def test_rotation_swaps(self):
        assert source_dimensions(_source_input(rotation="90").data) == (1080, 1920)
        assert source_dimensions(_source_input(rotation="180").data) == (1920, 1080)
        assert source_dimensions(_source_input(rotation="270.000").data) == (1080, 1920)

    def test_none_when_absent(self):
        assert source_dimensions({"asset_id": "a"}) is None
        assert source_dimensions({"technical": {"video": [{"width": "x"}]}}) is None


# ---------------------------------------------------------------------------
# Job settings
# ---------------------------------------------------------------------------


class TestJobSettings:
    def test_center_crop_is_fill_with_both_dimensions(self):
        _, plan, settings_ = _plan_and_settings(_reframe_config())
        groups = settings_["Settings"]["OutputGroups"]
        assert [g["Name"] for g in groups] == ["Reframe social_9x16", "Reframe social_1x1"]
        vd = groups[0]["Outputs"][0]["VideoDescription"]
        assert (vd["Width"], vd["Height"], vd["ScalingBehavior"]) == (1080, 1920, "FILL")
        assert "Crop" not in vd
        assert vd["CodecSettings"]["Codec"] == "H_264"
        assert vd["CodecSettings"]["H264Settings"]["MaxBitrate"] == 8_000_000
        assert groups[0]["Outputs"][0]["AudioDescriptions"]
        assert plan[0]["framing_label"] == "center_crop"
        assert plan[0]["output_prefix"].endswith("/outputs/00_social_9x16/")

    def test_letterbox_is_fit(self):
        _, _, settings_ = _plan_and_settings(
            _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "letterbox"})
        )
        vd = settings_["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert vd["ScalingBehavior"] == "FIT"

    def test_smart_crop_is_smart_crop_and_unaccelerated(self):
        _, _, settings_ = _plan_and_settings(
            _reframe_config(reframe={"aspect_ratios": ["4x5"], "framing": "smart_crop"})
        )
        vd = settings_["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert vd["ScalingBehavior"] == "SMART_CROP"
        assert (vd["Width"], vd["Height"]) == (1080, 1350)
        assert settings_["AccelerationSettings"] == {"Mode": "DISABLED"}

    def test_anchored_crop_emits_a_crop_rectangle(self):
        _, plan, settings_ = _plan_and_settings(
            _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "anchored_crop:left"})
        )
        vd = settings_["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert vd["Crop"] == {"X": 0, "Y": 0, "Width": 606, "Height": 1080}
        assert vd["ScalingBehavior"] == "DEFAULT"
        assert plan[0]["crop"] == vd["Crop"]

    def test_anchored_crop_without_dimensions_is_a_permanent_error(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "anchored_crop:left"})
        with pytest.raises(ValueError, match="source-media-info"):
            _plan_and_settings(cfg, dims=None)

    def test_source_resolution_without_dimensions_is_a_permanent_error(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "resolution": "source"})
        with pytest.raises(ValueError, match="resolution 'source'"):
            _plan_and_settings(cfg, dims=None)

    def test_crop_plan_box_is_the_crop(self):
        cfg = _reframe_config(
            reframe={
                "aspect_ratios": ["9x16"],
                "framing": {"kind": "crop_plan", "boxes": [_box(x=100)]},
            }
        )
        _, _, settings_ = _plan_and_settings(cfg)
        vd = settings_["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"]
        assert vd["Crop"] == {"X": 100, "Y": 0, "Width": 608, "Height": 1080}

    def test_queue_from_environment(self):
        with patch.dict(
            os.environ, {"MEDIACONVERT_QUEUE_ARN": "arn:aws:mediaconvert:us-east-1:1:queues/ml"}
        ):
            _, _, settings_ = _plan_and_settings(_reframe_config())
        assert settings_["Queue"] == "arn:aws:mediaconvert:us-east-1:1:queues/ml"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MEDIACONVERT_QUEUE_ARN", None)
            _, _, settings_ = _plan_and_settings(_reframe_config())
        assert "Queue" not in settings_

    def test_video_only_source_drops_audio(self):
        cfg = _reframe_config()
        config = MediaConvertSubmitConfigV2(**cfg)
        plan = build_output_plan(
            "data", "p", config, has_audio=False, source_dimensions=(1920, 1080)
        )
        settings_ = build_job_settings(
            type("S", (), {"s3_uri": "s3://i/x.mp4", "bucket": "i", "key": "x.mp4"})(),
            plan,
            config,
            _ctx(cfg),
            has_audio=False,
        )
        assert "AudioDescriptions" not in settings_["Settings"]["OutputGroups"][0]["Outputs"][0]


# ---------------------------------------------------------------------------
# Handler legs
# ---------------------------------------------------------------------------


class TestHandlerSubmit:
    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_submit_carries_reframed_plan_in_the_handle(self, _snap, mock_create):
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        out = handler.__wrapped__(_ctx(_reframe_config()), _source_input())
        plan = out.data["metadata"]["output_plan"]
        assert [e["kind"] for e in plan] == ["reframed_video", "reframed_video"]
        assert plan[0]["width"] == 1080 and plan[0]["height"] == 1920
        sent = mock_create.call_args.args[0]
        assert (
            sent["Settings"]["OutputGroups"][0]["Outputs"][0]["VideoDescription"]["Width"] == 1080
        )

    def test_smart_crop_outside_supported_regions_is_permanent(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "smart_crop"})
        with patch.dict(os.environ, {"AWS_REGION": "eu-central-1"}):
            with pytest.raises(NodePermanentError, match="eu-central-1"):
                handler.__wrapped__(_ctx(cfg), _source_input())

    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_smart_crop_in_a_supported_region_submits(self, _snap, mock_create):
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "smart_crop"})
        region = sorted(SMART_CROP_REGIONS)[0]
        with patch.dict(os.environ, {"AWS_REGION": region}):
            out = handler.__wrapped__(_ctx(cfg), _source_input())
        assert out.data["job_id"] == "job-9"

    def test_bad_runtime_ratio_is_permanent_not_contract(self):
        """A trigger-form value the resolver substituted can be wrong at run time."""
        cfg = _reframe_config(reframe={"aspect_ratios": ["0:7"]})
        with pytest.raises(NodePermanentError, match="Invalid mediaconvert-submit configuration"):
            handler.__wrapped__(_ctx(cfg), _source_input())

    def test_anchored_crop_needs_media_info_upstream(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["9x16"], "framing": "anchored_crop:left"})
        bare = NodeInput(data={"asset_id": "a", "source_uri": "s3://ingest/x.mp4"})
        with pytest.raises(NodePermanentError, match="source-media-info"):
            handler.__wrapped__(_ctx(cfg), bare)


class _Assets:
    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def register_representation(self, asset_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"asset_id": asset_id, **kwargs})
        return {"representationId": f"rep-{len(self.calls)}", "version": 1}


def _completion(plan: list[dict[str, Any]], paths: list[str] | None = None) -> NodeInput:
    return NodeInput(
        data={
            "job_handle": {
                "event_source": "aws.mediaconvert",
                "job_id": "job-9",
                "metadata": {
                    "source_asset_id": "asset-42",
                    "source_representation_id": "rep-src",
                    "source_basename": "match",
                    "output_plan": plan,
                    "register_outputs": True,
                },
            },
            "terminal_status": "COMPLETE",
            "output_paths": {str(i): p for i, p in enumerate(paths or [])},
        }
    )


class TestHandlerCompletion:
    def test_reframed_outputs_are_described_not_registered(self):
        cfg = _reframe_config()
        config = MediaConvertSubmitConfigV2(**cfg)
        plan = build_output_plan(
            "data", "executions/e1/nodes/n/mediaconvert", config, source_dimensions=(1920, 1080)
        )
        ctx = _ctx(cfg)
        ctx.assets = _Assets()
        out = handler.__wrapped__(ctx, _completion(plan))
        assert ctx.assets.calls == []
        assert out.data["representation_count"] == 0
        assert out.data["output_count"] == 2
        first = out.data["outputs"][0]
        assert (
            first["uri"]
            == "s3://data/executions/e1/nodes/n/mediaconvert/outputs/00_social_9x16/match_social_9x16.mp4"
        )
        assert first["aspect_ratio"] == "9x16"
        assert (first["width"], first["height"]) == (1080, 1920)
        assert first["framing"] == {"kind": "center_crop"}
        assert first["content_type"] == "video/mp4"
        assert out.data["source_asset_id"] == "asset-42"

    def test_actual_paths_win_over_expected(self):
        cfg = _reframe_config(reframe={"aspect_ratios": ["1x1"]})
        config = MediaConvertSubmitConfigV2(**cfg)
        plan = build_output_plan(
            "data", "executions/e1/nodes/n/mediaconvert", config, source_dimensions=(1920, 1080)
        )
        actual = "s3://data/executions/e1/nodes/n/mediaconvert/outputs/00_social_1x1/match_social_1x1.mp4"
        described = describe_reframed_outputs(
            plan, source_basename="other", actual_output_paths=[actual]
        )
        assert described[0]["uri"] == actual

    def test_mixed_ladder_registers_proxy_and_describes_reframed(self):
        cfg = _reframe_config(
            outputs=[{"kind": "proxy_video", "name": "proxy", "codec": "H264"}],
            reframe={"aspect_ratios": ["9x16"]},
        )
        config = MediaConvertSubmitConfigV2(**cfg)
        plan = build_output_plan("data", "p", config, source_dimensions=(1920, 1080))
        ctx = _ctx(cfg)
        ctx.assets = _Assets()
        out = handler.__wrapped__(ctx, _completion(plan))
        assert len(ctx.assets.calls) == 1  # the proxy only
        assert out.data["representation_count"] == 1
        assert out.data["output_count"] == 1
        assert out.data["outputs"][0]["aspect_ratio"] == "9x16"


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "preset_id", ["social-vertical-9x16", "social-pack-9x16-1x1-16x9", "social-letterbox-9x16"]
)
def test_social_presets_validate_and_expand(preset_id):
    import json
    from pathlib import Path

    preset = json.loads((Path(__file__).parents[1] / "presets" / f"{preset_id}.json").read_text())
    config = MediaConvertSubmitConfigV2(**preset["configuration"])
    assert config.reframed_video_outputs
    assert all(o.kind == "reframed_video" for o in config.outputs)
    assert preset["node_version_range"] == ">=1.0.0 <2.0.0"


class TestDeclaredWiredParameters:
    """Every parameter the manifest declares must pass the strict config model. A body that
    sets ``asset_id`` / ``representation_id`` (the social-reframe templates do, as wired
    ``{{...}}`` references) was refused with 'Extra inputs are not permitted' and every
    run failed."""

    def test_asset_and_representation_ids_are_accepted(self):
        config = MediaConvertSubmitConfigV2(
            **_reframe_config(
                asset_id="01a1ba65b542_bb0a328beda8", representation_id="rep-762ffd6c"
            )
        )
        assert config.asset_id == "01a1ba65b542_bb0a328beda8"
        assert config.representation_id == "rep-762ffd6c"

    def test_they_default_to_empty(self):
        config = MediaConvertSubmitConfigV2(**_reframe_config())
        assert config.asset_id == "" and config.representation_id == ""

    def test_every_manifest_parameter_is_a_model_field(self):
        import json
        from pathlib import Path

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        declared = {p["name"] for p in manifest["parameters"]}
        missing = declared - set(MediaConvertSubmitConfigV2.model_fields)
        assert not missing, f"declared but refused by the strict config model: {sorted(missing)}"


class TestOddCropBoxes:
    """2.8.4: MediaConvert's Crop needs even values, so odd boxes round down."""

    def test_an_odd_box_rounds_down_to_even(self) -> None:
        plan = CropPlan.model_validate(
            {
                "aspect_ratio": "9x16",
                "source_width": 1280,
                "source_height": 720,
                "boxes": [
                    {"t_ms": 0, "x": 123, "y": 1, "width": 405, "height": 720},
                    {"t_ms": 9340, "x": 701, "y": 0, "width": 405, "height": 719},
                ],
            }
        )
        boxes = [(b.x, b.y, b.width, b.height) for b in plan.boxes]
        assert boxes == [(122, 0, 404, 720), (700, 0, 404, 718)]

    def test_an_even_box_is_unchanged(self) -> None:
        plan = CropPlan.model_validate(
            {
                "aspect_ratio": "9x16",
                "source_width": 1280,
                "source_height": 720,
                "boxes": [{"t_ms": 0, "x": 124, "y": 0, "width": 404, "height": 720}],
            }
        )
        assert (plan.boxes[0].x, plan.boxes[0].width) == (124, 404)
