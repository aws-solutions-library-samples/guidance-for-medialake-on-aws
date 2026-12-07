"""Custom aspect ratios (mediaconvert-submit 2.5.0).

The seven catalog ratios stay as presets. A custom ``W:H`` is accepted anywhere a
ratio key is, normalised to one canonical key (lowest terms, collapsed onto a preset
when it equals one), sized from the resolution class with even sides, and refused
for smart crop when it is landscape.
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
from handler import handler  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from reframe import (  # noqa: E402
    ASPECT_RATIOS,
    CUSTOM_RATIO_MAX_SIDE,
    CropPlan,
    ReframeBlock,
    expand_reframe,
    is_known_ratio,
    normalize_ratio_key,
    parse_ratio_list,
    resolve_ratio,
    smart_crop_allowed,
    target_size,
)


class TestNormalize:
    @pytest.mark.parametrize(
        ("raw", "key"),
        [
            ("5:7", "5x7"),
            ("5x7", "5x7"),
            (" 5 : 7 ", "5x7"),
            ("10:14", "5x7"),
            ("5/7", "5x7"),
            ("21:9", "7x3"),
            ("4X3", "4x3"),
        ],
    )
    def test_custom_spellings_reduce_to_one_key(self, raw: str, key: str) -> None:
        assert normalize_ratio_key(raw) == key

    @pytest.mark.parametrize(
        ("raw", "key"),
        [
            ("9x16", "9x16"),
            ("9:16", "9x16"),
            ("18:32", "9x16"),
            ("2:2", "1x1"),
            ("32:18", "16x9"),
            ("1.91x1", "1.91x1"),
            ("1.91:1", "1.91x1"),
            ("191:100", "1.91x1"),
        ],
    )
    def test_a_ratio_equal_to_a_preset_uses_the_preset_key(self, raw: str, key: str) -> None:
        assert normalize_ratio_key(raw) == key

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ("", "empty"),
            ("vertical", "W:H"),
            ("5:0", "positive"),
            ("0:7", "positive"),
            ("-5:7", "positive"),
            ("101:100", "1 to 100"),
            ("1:4", "too narrow"),
            ("4:1", "too wide"),
            ("1.5:1", "whole numbers"),
            ("5:7:9", "W:H"),
        ],
    )
    def test_invalid_ratios_say_why(self, raw: str, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            normalize_ratio_key(raw)

    def test_is_known_ratio_needs_the_canonical_form(self) -> None:
        assert is_known_ratio("5x7")
        assert is_known_ratio("9x16")
        assert not is_known_ratio("10x14")
        assert not is_known_ratio("5:7")
        assert not is_known_ratio("nope")

    @given(st.integers(1, 100), st.integers(1, 100))
    @settings(max_examples=300, deadline=None)
    def test_normalising_is_idempotent_and_preserves_the_shape(self, w: int, h: int) -> None:
        if not (Fraction(1, 3) <= Fraction(w, h) <= 3):
            return
        key = normalize_ratio_key(f"{w}:{h}")
        assert normalize_ratio_key(key) == key
        assert resolve_ratio(key).ratio == Fraction(w, h)


class TestResolveAndSize:
    def test_presets_resolve_to_the_catalog(self) -> None:
        for key, spec in ASPECT_RATIOS.items():
            assert resolve_ratio(key) is spec

    def test_custom_portrait_has_a_1080_short_side(self) -> None:
        spec = resolve_ratio("5x7")
        assert (spec.width_1080, spec.height_1080) == (1080, 1512)
        assert spec.label == "5:7 custom"
        assert spec.is_portrait_or_square

    def test_custom_landscape_has_a_1080_short_side(self) -> None:
        spec = resolve_ratio("7x3")
        assert (spec.width_1080, spec.height_1080) == (2520, 1080)
        assert not spec.is_portrait_or_square

    def test_resolve_refuses_a_non_canonical_key(self) -> None:
        with pytest.raises(ValueError, match="'5x7'"):
            resolve_ratio("10x14")

    @pytest.mark.parametrize(
        ("key", "resolution", "size"),
        [
            ("5x7", "1080", (1080, 1512)),
            ("5x7", "720", (720, 1008)),
            ("7x3", "720", (1680, 720)),
            ("4x3", "1080", (1440, 1080)),
        ],
    )
    def test_target_size_for_custom_ratios(self, key: str, resolution: str, size: tuple) -> None:
        assert target_size(key, resolution) == size

    def test_source_resolution_fits_the_source_without_upscaling(self) -> None:
        width, height = target_size("5x7", "source", source_width=1920, source_height=1080)
        assert height == 1080 and width == 770
        assert width % 2 == 0 and height % 2 == 0

    @given(st.integers(1, 100), st.integers(1, 100), st.sampled_from(["720", "1080"]))
    @settings(max_examples=300, deadline=None)
    def test_every_custom_size_is_even_and_bounded(self, w: int, h: int, res: str) -> None:
        if not (Fraction(1, 3) <= Fraction(w, h) <= 3):
            return
        width, height = target_size(normalize_ratio_key(f"{w}:{h}"), res)
        assert width % 2 == 0 and height % 2 == 0
        assert min(width, height) == int(res)
        assert max(width, height) <= CUSTOM_RATIO_MAX_SIDE

    def test_smart_crop_follows_the_shape(self) -> None:
        assert smart_crop_allowed("5x7")
        assert smart_crop_allowed("1x1")
        assert not smart_crop_allowed("7x3")
        assert not smart_crop_allowed("garbage")


class TestReframeBlock:
    def test_presets_and_custom_merge_in_order_without_duplicates(self) -> None:
        block = ReframeBlock(
            aspect_ratios=["9x16", "1x1"], custom_aspect_ratios="5:7, 18:32, 10:14"
        )
        assert block.aspect_ratios == ["9x16", "1x1", "5x7"]
        assert block.custom_aspect_ratios == []

    def test_custom_only_is_allowed(self) -> None:
        block = ReframeBlock(aspect_ratios=[], custom_aspect_ratios="5:7")
        assert block.aspect_ratios == ["5x7"]

    def test_an_empty_custom_text_field_is_no_ratios(self) -> None:
        block = ReframeBlock(aspect_ratios=["9x16"], custom_aspect_ratios="")
        assert block.aspect_ratios == ["9x16"]

    def test_no_ratio_at_all_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="at least one aspect ratio"):
            ReframeBlock(aspect_ratios=[], custom_aspect_ratios=" ")

    def test_every_bad_custom_ratio_is_named(self) -> None:
        with pytest.raises(ValidationError) as info:
            ReframeBlock(aspect_ratios=["9x16"], custom_aspect_ratios="5:7, 9:1, abc")
        text = str(info.value)
        assert "9:1" in text and "abc" in text and "5:7" not in text.split("custom_aspect")[1][:2]

    def test_landscape_custom_ratio_refuses_smart_crop(self) -> None:
        with pytest.raises(ValidationError, match="7x3"):
            ReframeBlock(aspect_ratios=["9x16"], custom_aspect_ratios="21:9", framing="smart_crop")

    def test_portrait_custom_ratio_allows_smart_crop(self) -> None:
        block = ReframeBlock(aspect_ratios=[], custom_aspect_ratios="5:7", framing="smart_crop")
        assert block.framing.kind == "smart_crop"

    def test_expansion_names_and_sizes_custom_outputs(self) -> None:
        block = ReframeBlock(aspect_ratios=["9x16"], custom_aspect_ratios="5:7")
        outs = expand_reframe(block)
        assert [o["aspect_ratio"] for o in outs] == ["9x16", "5x7"]
        assert [o["name"] for o in outs] == ["social_9x16", "social_5x7"]

    def test_parse_ratio_list_accepts_lists_strings_and_none(self) -> None:
        assert parse_ratio_list(None) == []
        assert parse_ratio_list("5:7; 4:3") == ["5:7", "4:3"]
        assert parse_ratio_list(["9x16", "5:7, 4:3"]) == ["9x16", "5:7", "4:3"]


class TestConfigModel:
    def _config(self, reframe: dict[str, Any]) -> dict[str, Any]:
        return {"input": {"source_mode": "upstream"}, "outputs": [], "reframe": reframe}

    def test_reframed_output_stores_the_canonical_key(self) -> None:
        out = ReframedVideoOutput(aspect_ratio="10:14")
        assert out.aspect_ratio == "5x7"

    def test_an_output_without_framing_defaults_to_a_centre_crop(self) -> None:
        """2.4.0 crashed with AttributeError here (the default was a plain dict)."""
        out = ReframedVideoOutput(aspect_ratio="9x16")
        assert out.framing.kind == "center_crop"

    def test_crop_plan_aspect_ratio_is_canonical(self) -> None:
        plan = CropPlan(
            boxes=[{"t_ms": 0, "x": 0, "y": 0, "width": 770, "height": 1078}],
            aspect_ratio="10:14",
        )
        assert plan.aspect_ratio == "5x7"

    def test_preset_and_custom_together_respect_the_output_cap(self) -> None:
        many = ", ".join(f"{w}:{w + 1}" for w in range(2, 12))
        with pytest.raises(ValidationError, match="at most"):
            MediaConvertSubmitConfigV2.model_validate(
                self._config({"aspect_ratios": ["9x16"], "custom_aspect_ratios": many})
            )

    def test_crop_plan_box_must_fit_a_custom_ratio(self) -> None:
        cfg = self._config(
            {
                "aspect_ratios": [],
                "custom_aspect_ratios": "5:7",
                "framing": {
                    "kind": "crop_plan",
                    "boxes": [{"t_ms": 0, "x": 0, "y": 0, "width": 608, "height": 1080}],
                },
            }
        )
        with pytest.raises(ValidationError, match="5x7"):
            MediaConvertSubmitConfigV2.model_validate(cfg)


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


def _source_input() -> NodeInput:
    return NodeInput(
        data={
            "asset_id": "asset-42",
            "source_uri": "s3://ingest/clip.mp4",
            "media_info": {"video": [{"width": 1920, "height": 1080, "codec": "AVC"}]},
        }
    )


class TestHandler:
    @patch("handler._create_job")
    @patch("handler._write_request_snapshot", return_value="s3://data/snap.json")
    def test_preset_plus_custom_submits_two_sized_outputs(self, _snap, mock_create) -> None:
        mock_create.return_value = {"Job": {"Id": "job-9", "Arn": "arn:job-9"}}
        cfg = {
            "input": {"source_mode": "upstream"},
            "outputs": [],
            "reframe": {"aspect_ratios": ["9x16"], "custom_aspect_ratios": "5:7"},
        }
        out = handler.__wrapped__(_ctx(cfg), _source_input())
        plan = out.data["metadata"]["output_plan"]
        assert [(e["aspect_ratio"], e["width"], e["height"]) for e in plan] == [
            ("9x16", 1080, 1920),
            ("5x7", 1080, 1512),
        ]
        outputs = mock_create.call_args.args[0]["Settings"]["OutputGroups"]
        sizes = [
            (
                g["Outputs"][0]["VideoDescription"]["Width"],
                g["Outputs"][0]["VideoDescription"]["Height"],
            )
            for g in outputs
        ]
        assert sizes == [(1080, 1920), (1080, 1512)]

    @patch("handler._create_job")
    def test_landscape_custom_smart_crop_never_reaches_mediaconvert(self, mock_create) -> None:
        cfg = {
            "input": {"source_mode": "upstream"},
            "outputs": [],
            "reframe": {
                "aspect_ratios": [],
                "custom_aspect_ratios": "21:9",
                "framing": "smart_crop",
            },
        }
        with pytest.raises(NodePermanentError, match="Invalid mediaconvert-submit configuration"):
            handler.__wrapped__(_ctx(cfg), _source_input())
        mock_create.assert_not_called()
