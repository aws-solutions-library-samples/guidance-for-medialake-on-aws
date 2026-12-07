"""Tone mapping / display encoding tests.

The whole point of this module is that scene-linear values above 1.0 must survive
into a visible 8-bit image instead of clipping to white, so the assertions here are
about ordering and headroom rather than exact numbers.
"""

from __future__ import annotations

import numpy as np
import pytest

from tonemap import (
    DEFAULT_TONE_MAP,
    TONE_MAPS,
    display_referred_u8,
    linear_to_srgb_u8,
    srgb_encode,
    tone_map_linear,
)


class TestToneMapLinear:
    @pytest.mark.parametrize("curve", TONE_MAPS)
    def test_output_bounded_0_1(self, curve):
        values = np.array([0.0, 0.18, 1.0, 4.0, 100.0, 1e6], dtype=np.float32)
        out = tone_map_linear(values, tone_map=curve)
        assert out.min() >= 0.0
        assert out.max() <= 1.0

    @pytest.mark.parametrize("curve", TONE_MAPS)
    def test_monotonic_non_decreasing(self, curve):
        values = np.linspace(0.0, 50.0, 256, dtype=np.float32)
        out = tone_map_linear(values, tone_map=curve)
        assert np.all(np.diff(out) >= -1e-6)

    @pytest.mark.parametrize("curve", ["aces", "reinhard"])
    def test_hdr_highlights_keep_headroom(self, curve):
        """A value above 1.0 must stay distinguishable, unlike a hard clip."""
        out = tone_map_linear(np.array([1.0, 2.0, 8.0], dtype=np.float32), tone_map=curve)
        assert out[0] < out[1] < out[2]

    def test_none_clips_at_one(self):
        out = tone_map_linear(np.array([0.5, 1.0, 9.0], dtype=np.float32), tone_map="none")
        assert out.tolist() == pytest.approx([0.5, 1.0, 1.0])

    def test_zero_maps_to_zero(self):
        for curve in TONE_MAPS:
            out = tone_map_linear(np.zeros((2, 2), dtype=np.float32), tone_map=curve)
            assert np.all(out == 0.0)

    def test_nan_inf_negative_are_neutralised(self):
        values = np.array([np.nan, np.inf, -np.inf, -3.0], dtype=np.float32)
        out = tone_map_linear(values, tone_map="aces")
        assert not np.any(np.isnan(out))
        assert out[0] == 0.0, "NaN should become black, not white"
        assert out[1] == pytest.approx(1.0), "+Inf should saturate"
        assert out[2] == 0.0
        assert out[3] == 0.0, "negative (out-of-gamut) should clamp to black"

    def test_unknown_curve_raises(self):
        with pytest.raises(ValueError, match="Unknown tone_map"):
            tone_map_linear(np.zeros(4, dtype=np.float32), tone_map="filmic")

    def test_default_is_aces(self):
        assert DEFAULT_TONE_MAP == "aces"


class TestSrgbEncode:
    def test_endpoints(self):
        out = srgb_encode(np.array([0.0, 1.0], dtype=np.float32))
        assert out[0] == pytest.approx(0.0)
        assert out[1] == pytest.approx(1.0, abs=1e-5)

    def test_mid_grey_is_brightened(self):
        """sRGB encoding lifts linear 0.18 to roughly 0.46 perceptual."""
        out = srgb_encode(np.array([0.18], dtype=np.float32))
        assert 0.44 < float(out[0]) < 0.48

    def test_linear_segment_near_black(self):
        out = srgb_encode(np.array([0.001], dtype=np.float32))
        assert out[0] == pytest.approx(0.001 * 12.92, rel=1e-4)


class TestLinearToSrgbU8:
    def test_shape_and_dtype_rgb(self):
        out = linear_to_srgb_u8(np.zeros((4, 5, 3), dtype=np.float32))
        assert out.shape == (4, 5, 3)
        assert out.dtype == np.uint8

    def test_greyscale_input_becomes_single_channel(self):
        out = linear_to_srgb_u8(np.zeros((4, 5), dtype=np.float32))
        assert out.shape == (4, 5, 1)

    def test_alpha_appended_and_not_tone_mapped(self):
        rgb = np.zeros((2, 2, 3), dtype=np.float32)
        alpha = np.array([[0.0, 0.5], [1.0, 2.0]], dtype=np.float32)
        out = linear_to_srgb_u8(rgb, alpha=alpha)
        assert out.shape == (2, 2, 4)
        # 0.5 coverage stays linear 0.5 -> 128, proving no sRGB curve was applied.
        assert out[0, 1, 3] == 128
        assert out[1, 0, 3] == 255
        assert out[1, 1, 3] == 255, "alpha above 1.0 clips"

    def test_exposure_brightens(self):
        rgb = np.full((1, 1, 3), 0.1, dtype=np.float32)
        base = linear_to_srgb_u8(rgb, exposure=0.0)
        hotter = linear_to_srgb_u8(rgb, exposure=2.0)
        assert int(hotter[0, 0, 0]) > int(base[0, 0, 0])

    def test_negative_exposure_darkens(self):
        rgb = np.full((1, 1, 3), 0.5, dtype=np.float32)
        assert int(linear_to_srgb_u8(rgb, exposure=-2.0)[0, 0, 0]) < int(
            linear_to_srgb_u8(rgb)[0, 0, 0]
        )

    def test_shadow_to_midtone_detail_is_preserved(self):
        """The 0-2 linear range (where image detail lives) must not posterise."""
        ramp = np.linspace(0.0, 2.0, 48, dtype=np.float32).reshape(1, 48, 1)
        rgb = np.repeat(ramp, 3, axis=2)
        out = linear_to_srgb_u8(rgb, tone_map="aces")
        # 48 input steps -> ~38 distinct codes; the top of the range compresses by
        # design. Anything near-or-below half would mean real banding.
        assert len(np.unique(out)) >= 30, "tone curve posterised the midtones"

    def test_highlights_above_one_retain_headroom(self):
        """A naive clip would map every one of these to 255; a tone curve must not."""
        values = np.array(
            [[[1.0, 1.0, 1.0]], [[2.0, 2.0, 2.0]], [[6.0, 6.0, 6.0]]], dtype=np.float32
        )
        out = linear_to_srgb_u8(values, tone_map="aces")
        levels = [int(out[i, 0, 0]) for i in range(3)]
        assert levels[0] < levels[1] < levels[2], levels
        assert levels[0] < 255, "diffuse white should not already be clipped"

    def test_clip_curve_loses_highlight_detail_that_aces_keeps(self):
        """Documents exactly what the tone curve buys over the old clip behaviour."""
        values = np.full((1, 3, 3), 1.0, dtype=np.float32)
        values[0, 1] = 3.0
        values[0, 2] = 9.0
        clipped = linear_to_srgb_u8(values, tone_map="none")
        mapped = linear_to_srgb_u8(values, tone_map="aces")
        assert len(np.unique(clipped)) == 1, "clip should flatten all three to white"
        assert len(np.unique(mapped)) == 3, "aces should keep all three distinct"


class TestDisplayReferredU8:
    def test_scales_without_curve(self):
        out = display_referred_u8(np.array([[[0.0, 0.5, 1.0]]], dtype=np.float32))
        assert out.reshape(-1).tolist() == [0, 128, 255]

    def test_clips_out_of_range(self):
        out = display_referred_u8(np.array([[[-1.0, 2.0, 0.25]]], dtype=np.float32))
        assert out.reshape(-1).tolist() == [0, 255, 64]

    def test_alpha_appended(self):
        out = display_referred_u8(
            np.zeros((1, 1, 3), dtype=np.float32), np.ones((1, 1), dtype=np.float32)
        )
        assert out.shape == (1, 1, 4)
        assert out[0, 0, 3] == 255
