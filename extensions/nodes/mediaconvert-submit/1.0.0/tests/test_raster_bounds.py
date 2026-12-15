"""Output sizes stay inside MediaConvert's raster limits for any source shape.

Seen on a dev deployment: the Default Video Pipeline on a 472x16 source failed
both jobs. The 320 px frame sequence came out 320x12 ("Resolution [320 x 12]
out of supported range"), and the 1080 px proxy 31860x1080 ("Maximum resolution
is [8192] x [4320]"). An ordinary source must keep exactly the job it had.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from job_builder import (  # noqa: E402
    RASTER_MAX_LONG_SIDE,
    RASTER_MAX_SHORT_SIDE,
    RASTER_MIN_SIDE,
    bounded_raster,
    build_job_settings,
    build_output_plan,
)

#: The Default Video Pipeline's two jobs: the 1080p proxy, and the frame grabs
#: with their 240p carrier.
PROXY = {"kind": "proxy_video", "name": "proxy", "codec": "H264", "max_height": 1080}
CARRIER = {"kind": "proxy_video", "name": "carrier", "codec": "H264", "max_height": 240}
FRAMES = {"kind": "frame_sequence", "name": "frames", "format": "JPEG", "width": 320}


class _Ctx:
    tenant_id = "t1"
    pipeline_id = "p1"
    execution_id = "e1"
    instance_id = "n_submit"
    correlation_id = "c1"


def _sizes(outputs: list[dict[str, Any]], dims: tuple[int, int] | None) -> list[dict]:
    config = MediaConvertSubmitConfigV2(input={"source_mode": "upstream"}, outputs=outputs)
    plan = build_output_plan("data", "executions/e1/nodes/n", config, source_dimensions=dims)
    settings = build_job_settings(
        type("S", (), {"s3_uri": "s3://in/x.mp4", "bucket": "in", "key": "x.mp4"})(),
        plan,
        config,
        _Ctx(),
    )
    return [
        {
            k: v
            for k, v in group["Outputs"][0]["VideoDescription"].items()
            if k in ("Width", "Height")
        }
        for group in settings["Settings"]["OutputGroups"]
    ]


def _fits(width: int, height: int) -> bool:
    return (
        min(width, height) >= RASTER_MIN_SIDE
        and max(width, height) <= RASTER_MAX_LONG_SIDE
        and min(width, height) <= RASTER_MAX_SHORT_SIDE
    )


class TestTheDevFailure:
    def test_a_472x16_source_gets_frames_mediaconvert_accepts(self):
        [carrier, frames] = _sizes([CARRIER, FRAMES], (472, 16))
        assert carrier == {"Height": 240}  # 7080x240 already fits: left to MediaConvert
        assert frames == {"Width": 944, "Height": 32}

    def test_a_472x16_source_gets_a_proxy_mediaconvert_accepts(self):
        [proxy] = _sizes([PROXY], (472, 16))
        assert proxy == {"Width": 8192, "Height": 278}

    def test_the_frame_sequence_records_the_width_it_was_encoded_at(self):
        from registration import register_output_representations  # noqa: PLC0415

        sys.path.insert(0, os.path.dirname(__file__))
        from test_handler import FakeAssets, _make_ctx  # noqa: PLC0415

        cfg = {"input": {"source_mode": "upstream"}, "outputs": [CARRIER, FRAMES]}
        assets = FakeAssets()
        config = MediaConvertSubmitConfigV2(**cfg)
        plan = build_output_plan("data", "p", config, source_dimensions=(472, 16))
        register_output_representations(
            _make_ctx(dict(cfg), assets=assets),
            output_plan=plan,
            source_asset_id="asset-1",
            source_representation_id="rep-src",
            source_basename="x",
            actual_output_paths=[],
        )
        assert assets.register_calls[1]["technical"]["width"] == 944


class TestOrdinarySourcesAreUnchanged:
    @pytest.mark.parametrize("dims", [(1920, 1080), (1080, 1920), (98, 112), (7680, 4320), None])
    def test_one_side_only_as_before(self, dims):
        assert _sizes([PROXY, CARRIER, FRAMES], dims) == [
            {"Height": 1080},
            {"Height": 240},
            {"Width": 320},
        ]


class TestBoundedRaster:
    def test_tall_and_narrow(self):
        # 16x472: a 240 px carrier would be 8 px wide; 320 px frames 9440 px tall.
        assert bounded_raster((16, 472), height=240) == (32, 944)
        assert bounded_raster((16, 472), width=320) == (278, 8192)  # portrait: 4320x8192

    def test_unknown_or_unusable_dimensions_leave_mediaconvert_to_size(self):
        assert bounded_raster(None, width=320) is None
        assert bounded_raster((0, 16), width=320) is None
        assert bounded_raster((472, 16)) is None

    @given(
        src_w=st.integers(min_value=1, max_value=20000),
        src_h=st.integers(min_value=1, max_value=20000),
        side=st.integers(min_value=32, max_value=4320),
        by_width=st.booleans(),
    )
    def test_any_bounded_size_fits_and_is_even(self, src_w, src_h, side, by_width):
        kwargs = {"width": side} if by_width else {"height": side}
        raster = bounded_raster((src_w, src_h), **kwargs)
        if raster is None:
            return
        width, height = raster
        assert _fits(width, height)
        assert width % 2 == 0 and height % 2 == 0

    @given(
        src_w=st.integers(min_value=1, max_value=20000),
        src_h=st.integers(min_value=1, max_value=20000),
    )
    def test_the_shape_is_kept_while_it_can_fit(self, src_w, src_h):
        raster = bounded_raster((src_w, src_h), width=320)
        ratio = max(src_w, src_h) / min(src_w, src_h)
        if raster is None or ratio > RASTER_MAX_LONG_SIDE / RASTER_MIN_SIDE / 1.1:
            return
        width, height = raster
        assert abs(width / height - src_w / src_h) / (src_w / src_h) < 0.1
