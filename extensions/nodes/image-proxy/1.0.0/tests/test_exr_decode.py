"""EXR decode tests — multi-part / AOV selection, deep flattening, windows.

These build real EXR files with the same bindings the node uses, because the whole
value of this module is in the awkward real-world shapes (a beauty layer hiding in
part 3, a deep file, overscan) that a mocked reader would not reproduce.
"""

from __future__ import annotations

import exr_decode
import numpy as np
import OpenEXR
import pytest

from exr_decode import (
    DeepBudgetExceededError,
    ExrDecodeError,
    _grouped_channel_map,
    decode_exr,
    flatten_deep,
    is_exr_bytes,
    read_exr_header_summary,
)

H, W = 6, 9


def const(value: float, shape: tuple[int, int] = (H, W)) -> np.ndarray:
    return np.full(shape, value, dtype=np.float32)


def write_exr(path, channels: dict, header: dict | None = None) -> str:
    with OpenEXR.File(header or {}, channels) as handle:
        handle.write(str(path))
    return str(path)


def write_parts(path, parts: list) -> str:
    with OpenEXR.File(parts) as handle:
        handle.write(str(path))
    return str(path)


def deep_channels(
    counts: np.ndarray, values: dict[str, list[list[float]]]
) -> dict[str, np.ndarray]:
    """Build deep object arrays from explicit per-pixel sample lists."""
    height, width = counts.shape
    out: dict[str, np.ndarray] = {}
    for name, per_pixel in values.items():
        arr = np.empty((height, width), dtype=object)
        index = 0
        for y in range(height):
            for x in range(width):
                n = int(counts[y, x])
                arr[y, x] = np.array(per_pixel[index][:n], dtype=np.float32)
                index += 1
        out[name] = arr
    return out


class TestMagic:
    def test_detects_exr(self):
        assert is_exr_bytes(b"\x76\x2f\x31\x01rest")

    def test_rejects_other(self):
        assert not is_exr_bytes(b"\x89PNG\r\n")
        assert not is_exr_bytes(b"")


class TestBasicDecode:
    def test_single_part_rgb(self, tmp_path):
        path = write_exr(
            tmp_path / "rgb.exr",
            {"R": const(0.1), "G": const(0.2), "B": const(0.3)},
        )
        decoded = decode_exr(path)
        assert decoded.rgb.shape == (H, W, 3)
        assert decoded.rgb.dtype == np.float32
        assert decoded.alpha is None
        assert decoded.info["exr_layer"] == "RGB"
        assert decoded.info["exr_multipart"] is False
        assert decoded.info["exr_deep"] is False

    def test_rgba_alpha_extracted(self, tmp_path):
        path = write_exr(
            tmp_path / "rgba.exr",
            {"R": const(0.4), "G": const(0.5), "B": const(0.6), "A": const(0.25)},
        )
        decoded = decode_exr(path)
        assert decoded.alpha is not None
        assert decoded.alpha.shape == (H, W)
        assert float(decoded.alpha.mean()) == pytest.approx(0.25, abs=1e-5)

    def test_scene_linear_values_above_one_survive(self, tmp_path):
        """HDR headroom must reach the caller untouched — clamping is tonemap's job."""
        path = write_exr(
            tmp_path / "hdr.exr",
            {"R": const(12.5), "G": const(0.0), "B": const(0.0)},
        )
        decoded = decode_exr(path)
        assert float(decoded.rgb[..., 0].max()) == pytest.approx(12.5, abs=1e-3)

    def test_half_float_source(self, tmp_path):
        path = write_exr(
            tmp_path / "half.exr",
            {
                "R": np.full((H, W), 1.5, dtype=np.float16),
                "G": np.full((H, W), 2.5, dtype=np.float16),
                "B": np.full((H, W), 3.5, dtype=np.float16),
            },
        )
        decoded = decode_exr(path)
        assert decoded.rgb.dtype == np.float32
        assert float(decoded.rgb[..., 2].max()) == pytest.approx(3.5, abs=1e-3)

    def test_greyscale_single_channel_replicated_to_rgb(self, tmp_path):
        path = write_exr(tmp_path / "y.exr", {"Y": const(0.7)})
        decoded = decode_exr(path)
        assert decoded.rgb.shape == (H, W, 3)
        assert np.allclose(decoded.rgb, 0.7, atol=1e-5)


class TestGroupedChannelMap:
    """Selection now runs on header metadata, so the module's reconstruction of the
    bindings' channel GROUPING must stay in step with the bindings themselves."""

    @pytest.mark.parametrize(
        "channels",
        [
            {"R": 0.1, "G": 0.2, "B": 0.3},
            {"R": 0.1, "G": 0.2, "B": 0.3, "A": 1.0},
            {"R": 0.1, "G": 0.2, "B": 0.3, "Z": 4.0},
            {"layer1.R": 0.1, "layer1.G": 0.2, "layer1.B": 0.3, "layer1.A": 1.0},
            {"layer1.R": 0.1, "layer1.G": 0.2, "layer1.B": 0.3, "A": 1.0},
            {"diffuse.R": 0.1, "diffuse.G": 0.2, "diffuse.B": 0.3, "diffuse.alpha": 1.0},
            {"layer1.X": 0.1, "layer1.Y": 0.2, "layer1.Z": 0.3, "layer1.A": 1.0},
            {"a.b.R": 0.1, "a.b.G": 0.2, "a.b.B": 0.3, "a.b.A": 1.0},
            {"Y": 0.5},
        ],
    )
    def test_matches_bindings(self, tmp_path, channels):
        path = write_exr(tmp_path / "grouping.exr", {k: const(v) for k, v in channels.items()})
        with OpenEXR.File(path) as opened:
            actual = {
                key: (1 if channel.pixels.ndim == 2 else int(channel.pixels.shape[2]))
                for key, channel in opened.parts[0].channels.items()
            }
        with OpenEXR.File(path, header_only=True) as probe:
            reconstructed = _grouped_channel_map(dict(probe.parts[0].header))
        assert reconstructed == actual


class TestSeparateAlpha:
    def test_top_level_alpha_used_for_aov_layer(self, tmp_path):
        # layer1.R/G/B + a shared top-level A groups to {"layer1", "A"}.
        path = write_exr(
            tmp_path / "aov_alpha.exr",
            {
                "layer1.R": const(0.4),
                "layer1.G": const(0.4),
                "layer1.B": const(0.4),
                "A": const(0.25),
            },
        )
        decoded = decode_exr(path)
        assert decoded.info["exr_layer"] == "layer1"
        assert decoded.alpha is not None
        assert np.allclose(decoded.alpha, 0.25, atol=1e-5)

    def test_layer_qualified_alpha_is_not_dropped(self, tmp_path):
        # diffuse.alpha is NOT folded into the diffuse group by the bindings, so it
        # has to be picked up explicitly or the coverage is silently lost.
        path = write_exr(
            tmp_path / "layer_alpha.exr",
            {
                "diffuse.R": const(0.4),
                "diffuse.G": const(0.4),
                "diffuse.B": const(0.4),
                "diffuse.alpha": const(0.5),
            },
        )
        decoded = decode_exr(path)
        assert decoded.info["exr_layer"] == "diffuse"
        assert decoded.alpha is not None
        assert np.allclose(decoded.alpha, 0.5, atol=1e-5)


class TestLayerSelection:
    def test_bare_rgba_beats_named_layer(self, tmp_path):
        path = write_exr(
            tmp_path / "both.exr",
            {
                "R": const(0.1),
                "G": const(0.1),
                "B": const(0.1),
                "A": const(1.0),
                "beauty.R": const(0.9),
                "beauty.G": const(0.9),
                "beauty.B": const(0.9),
            },
        )
        assert decode_exr(path).info["exr_layer"] == "RGBA"

    def test_beauty_layer_beats_data_passes(self, tmp_path):
        path = write_exr(
            tmp_path / "aov.exr",
            {
                "beauty.R": const(0.4),
                "beauty.G": const(0.5),
                "beauty.B": const(0.6),
                "Z": const(120.0),
                "N.R": const(0.1),
                "N.G": const(0.2),
                "N.B": const(0.3),
            },
        )
        assert decode_exr(path).info["exr_layer"] == "beauty"

    def test_colour_aov_beats_motion_and_depth(self, tmp_path):
        path = write_exr(
            tmp_path / "aov2.exr",
            {
                "diffuse.R": const(0.7),
                "diffuse.G": const(0.7),
                "diffuse.B": const(0.7),
                "motion.R": const(30.0),
                "motion.G": const(40.0),
                "motion.B": const(0.0),
                "Z": const(5.0),
            },
        )
        assert decode_exr(path).info["exr_layer"] == "diffuse"

    def test_cryptomatte_loses_to_real_colour(self, tmp_path):
        path = write_exr(
            tmp_path / "crypto.exr",
            {
                "cryptomatte00.R": const(9.0),
                "cryptomatte00.G": const(9.0),
                "cryptomatte00.B": const(9.0),
                "specular.R": const(0.2),
                "specular.G": const(0.3),
                "specular.B": const(0.4),
            },
        )
        assert decode_exr(path).info["exr_layer"] == "specular"

    def test_data_only_file_still_decodes(self, tmp_path):
        """A depth-only EXR should yield a greyscale proxy, not fail the pipeline."""
        path = write_exr(tmp_path / "zonly.exr", {"Z": const(3.5)})
        decoded = decode_exr(path)
        assert decoded.info["exr_layer"] == "Z"
        assert decoded.rgb.shape == (H, W, 3)


class TestMultiPart:
    def test_beauty_found_in_later_part(self, tmp_path):
        parts = [
            OpenEXR.Part(header={"name": "depth"}, channels={"Z": const(1.0)}),
            OpenEXR.Part(
                header={"name": "beauty"},
                channels={"R": const(0.25), "G": const(0.35), "B": const(0.45)},
            ),
        ]
        decoded = decode_exr(write_parts(tmp_path / "mp.exr", parts))
        assert decoded.info["exr_part_name"] == "beauty"
        assert decoded.info["exr_part_index"] == 1
        assert decoded.info["exr_multipart"] is True
        assert decoded.info["exr_part_count"] == 2

    def test_part_inventory_reported(self, tmp_path):
        parts = [
            OpenEXR.Part(
                header={"name": "rgba"},
                channels={"R": const(0.1), "G": const(0.1), "B": const(0.1)},
            ),
            OpenEXR.Part(header={"name": "extra"}, channels={"Z": const(2.0)}),
        ]
        decoded = decode_exr(write_parts(tmp_path / "inv.exr", parts))
        names = [p["name"] for p in decoded.info["exr_parts"]]
        assert names == ["rgba", "extra"]

    def test_header_summary_without_decoding_pixels(self, tmp_path):
        parts = [
            OpenEXR.Part(
                header={"name": "beauty"},
                channels={"R": const(0.1), "G": const(0.1), "B": const(0.1)},
            ),
            OpenEXR.Part(header={"name": "depth"}, channels={"Z": const(2.0)}),
        ]
        summary = read_exr_header_summary(write_parts(tmp_path / "hdr.exr", parts))
        assert summary["part_count"] == 2
        assert summary["multipart"] is True
        assert summary["deep"] is False
        assert summary["dataWindow"]["width"] == W
        assert summary["dataWindow"]["height"] == H
        assert "compression" in summary


class TestDisplayWindow:
    def test_overscan_cropped_to_display_window(self, tmp_path):
        path = write_exr(
            tmp_path / "over.exr",
            {"R": const(0.5, (10, 14)), "G": const(0.5, (10, 14)), "B": const(0.5, (10, 14))},
            header={
                "dataWindow": (np.array([-2, -2], np.int32), np.array([11, 7], np.int32)),
                "displayWindow": (np.array([0, 0], np.int32), np.array([9, 5], np.int32)),
            },
        )
        decoded = decode_exr(path)
        assert decoded.rgb.shape[:2] == (6, 10)
        assert decoded.info["exr_display_window_applied"] is True

    def test_partial_render_region_padded_at_correct_offset(self, tmp_path):
        path = write_exr(
            tmp_path / "region.exr",
            {"R": const(1.0, (3, 4)), "G": const(1.0, (3, 4)), "B": const(1.0, (3, 4))},
            header={
                "dataWindow": (np.array([2, 1], np.int32), np.array([5, 3], np.int32)),
                "displayWindow": (np.array([0, 0], np.int32), np.array([9, 5], np.int32)),
            },
        )
        decoded = decode_exr(path)
        assert decoded.rgb.shape[:2] == (6, 10)
        assert np.allclose(decoded.rgb[1:4, 2:6], 1.0), "data block misplaced"
        assert float(decoded.rgb[0, 0].sum()) == 0.0, "padding should be black"

    def test_matching_windows_are_untouched(self, tmp_path):
        path = write_exr(tmp_path / "same.exr", {"R": const(0.2), "G": const(0.2), "B": const(0.2)})
        assert "exr_display_window_applied" not in decode_exr(path).info


class TestFlattenDeep:
    def test_front_to_back_over_composite(self):
        """Hand-computed: front a=0.5 red over an opaque blue behind it."""
        samples = np.empty((1, 1), dtype=object)
        depth = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.array([[0.5, 0.0, 0.0, 0.5], [0.0, 0.0, 1.0, 1.0]], dtype=np.float32)
        depth[0, 0] = np.array([1.0, 2.0], dtype=np.float32)
        rgb, alpha = flatten_deep(samples, depth)
        # premultiplied over: 0.5*(1,0,0) + (1-0.5)*(0,0,1) = (0.5,0,0.5); a = 1.0
        assert rgb[0, 0].tolist() == pytest.approx([0.5, 0.0, 0.5], abs=1e-4)
        assert float(alpha[0, 0]) == pytest.approx(1.0, abs=1e-4)

    def test_depth_sorting_is_applied(self):
        """Same samples stored back-to-front must composite identically."""
        samples = np.empty((1, 1), dtype=object)
        depth = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.array([[0.0, 0.0, 1.0, 1.0], [0.5, 0.0, 0.0, 0.5]], dtype=np.float32)
        depth[0, 0] = np.array([2.0, 1.0], dtype=np.float32)
        rgb, alpha = flatten_deep(samples, depth)
        assert rgb[0, 0].tolist() == pytest.approx([0.5, 0.0, 0.5], abs=1e-4)

    def test_occluded_sample_is_hidden(self):
        """An opaque front sample must completely hide what is behind it."""
        samples = np.empty((1, 1), dtype=object)
        depth = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.array([[1.0, 0.0, 0.0, 1.0], [0.0, 1.0, 0.0, 1.0]], dtype=np.float32)
        depth[0, 0] = np.array([1.0, 9.0], dtype=np.float32)
        rgb, _ = flatten_deep(samples, depth)
        assert rgb[0, 0].tolist() == pytest.approx([1.0, 0.0, 0.0], abs=1e-4)

    def test_empty_pixels_are_transparent(self):
        samples = np.empty((1, 2), dtype=object)
        depth = np.empty((1, 2), dtype=object)
        samples[0, 0] = np.zeros((0, 4), dtype=np.float32)
        samples[0, 1] = np.array([[1.0, 1.0, 1.0, 1.0]], dtype=np.float32)
        depth[0, 0] = np.zeros((0,), dtype=np.float32)
        depth[0, 1] = np.array([1.0], dtype=np.float32)
        rgb, alpha = flatten_deep(samples, depth)
        assert float(alpha[0, 0]) == 0.0
        assert float(rgb[0, 0].sum()) == 0.0
        assert float(alpha[0, 1]) == pytest.approx(1.0, abs=1e-4)

    def test_all_empty_returns_zeros(self):
        samples = np.empty((2, 2), dtype=object)
        for index in np.ndindex(samples.shape):
            samples[index] = np.zeros((0, 4), dtype=np.float32)
        rgb, alpha = flatten_deep(samples, None)
        assert rgb.shape == (2, 2, 3)
        assert not rgb.any()
        assert not alpha.any()

    def test_partial_coverage_accumulates(self):
        """Two half-transparent samples must reach 0.75 alpha, not 1.0."""
        samples = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.array([[0.0, 0.0, 0.0, 0.5], [0.0, 0.0, 0.0, 0.5]], dtype=np.float32)
        _, alpha = flatten_deep(samples, None)
        assert float(alpha[0, 0]) == pytest.approx(0.75, abs=1e-4)

    def test_sample_budget_enforced(self):
        samples = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.zeros((10, 4), dtype=np.float32)
        with pytest.raises(DeepBudgetExceededError, match="samples"):
            flatten_deep(samples, None, max_samples=5)

    def test_mismatched_depth_counts_ignored_not_crashed(self):
        """A spec-violating file must not silently mis-pair samples."""
        samples = np.empty((1, 1), dtype=object)
        depth = np.empty((1, 1), dtype=object)
        samples[0, 0] = np.array([[0.0, 0.0, 0.0, 0.5], [0.0, 0.0, 0.0, 0.5]], dtype=np.float32)
        depth[0, 0] = np.array([1.0], dtype=np.float32)  # wrong length
        _, alpha = flatten_deep(samples, depth)
        assert float(alpha[0, 0]) == pytest.approx(0.75, abs=1e-4)


class TestDeepFiles:
    @staticmethod
    def _write_deep(path, storage, compression, counts, values, extra_header=None):
        header = {
            "name": "deepPart",
            "type": storage,
            "compression": compression,
        }
        if storage == OpenEXR.deeptile:
            header["tiles"] = OpenEXR.TileDescription()
        header.update(extra_header or {})
        part = OpenEXR.Part(header=header, channels=deep_channels(counts, values))
        with OpenEXR.File([part]) as handle:
            handle.write(str(path))
        return str(path)

    @pytest.mark.parametrize(
        "compression",
        [
            OpenEXR.NO_COMPRESSION,
            OpenEXR.RLE_COMPRESSION,
            OpenEXR.ZIPS_COMPRESSION,
        ],
    )
    def test_deep_scanline_all_compressions(self, tmp_path, compression):
        counts = np.array([[1, 2], [0, 1]])
        values = {
            "R": [[0.5], [0.5, 0.0], [], [0.25]],
            "G": [[0.0], [0.0, 0.0], [], [0.25]],
            "B": [[0.0], [0.0, 1.0], [], [0.25]],
            "A": [[1.0], [0.5, 1.0], [], [1.0]],
            "Z": [[1.0], [1.0, 2.0], [], [1.0]],
        }
        path = self._write_deep(
            tmp_path / f"deep_{compression}.exr",
            OpenEXR.deepscanline,
            compression,
            counts,
            values,
        )
        decoded = decode_exr(path)
        assert decoded.info["exr_deep"] is True
        assert decoded.info["exr_deep_flattened"] is True
        assert decoded.rgb.shape == (2, 2, 3)
        assert decoded.alpha is not None
        # Pixel (0,0): single opaque red sample.
        assert decoded.rgb[0, 0].tolist() == pytest.approx([0.5, 0.0, 0.0], abs=1e-4)
        # Pixel (1,0): no samples -> transparent.
        assert float(decoded.alpha[1, 0]) == 0.0

    def test_deep_tile(self, tmp_path):
        counts = np.array([[1, 1], [1, 1]])
        values = {
            "R": [[0.3]] * 4,
            "G": [[0.0]] * 4,
            "B": [[0.0]] * 4,
            "A": [[1.0]] * 4,
            "Z": [[4.0]] * 4,
        }
        path = self._write_deep(
            tmp_path / "deeptile.exr",
            OpenEXR.deeptile,
            OpenEXR.ZIPS_COMPRESSION,
            counts,
            values,
        )
        decoded = decode_exr(path)
        assert decoded.info["exr_deep"] is True
        assert decoded.rgb[0, 0].tolist() == pytest.approx([0.3, 0.0, 0.0], abs=1e-4)

    def test_deep_header_summary_flags_deep(self, tmp_path):
        counts = np.array([[1]])
        values = {"R": [[0.1]], "G": [[0.1]], "B": [[0.1]], "A": [[1.0]], "Z": [[1.0]]}
        path = self._write_deep(
            tmp_path / "deep_sum.exr",
            OpenEXR.deepscanline,
            OpenEXR.ZIPS_COMPRESSION,
            counts,
            values,
        )
        summary = read_exr_header_summary(path)
        assert summary["deep"] is True
        assert summary["parts"][0]["deep"] is True

    def test_deep_pixel_budget_enforced(self, tmp_path):
        counts = np.array([[1, 1], [1, 1]])
        values = {
            "R": [[0.1]] * 4,
            "G": [[0.1]] * 4,
            "B": [[0.1]] * 4,
            "A": [[1.0]] * 4,
            "Z": [[1.0]] * 4,
        }
        path = self._write_deep(
            tmp_path / "deep_big.exr",
            OpenEXR.deepscanline,
            OpenEXR.ZIPS_COMPRESSION,
            counts,
            values,
        )
        with pytest.raises(DeepBudgetExceededError, match="px budget"):
            decode_exr(path, max_deep_pixels=2)

    def test_deep_budget_checked_before_pixels_are_read(self, tmp_path, monkeypatch):
        """The budget exists to avoid an OOM, so it must be decided on the header.

        The bindings decode every channel of every part eagerly at ``File(path)``, so
        a check made after that open happens after the allocation it should refuse."""
        counts = np.array([[1, 1], [1, 1]])
        values = {
            "R": [[0.1]] * 4,
            "G": [[0.1]] * 4,
            "B": [[0.1]] * 4,
            "A": [[1.0]] * 4,
            "Z": [[1.0]] * 4,
        }
        path = self._write_deep(
            tmp_path / "deep_gate.exr",
            OpenEXR.deepscanline,
            OpenEXR.ZIPS_COMPRESSION,
            counts,
            values,
        )
        opens: list[bool] = []

        class _SpyOpenEXR:
            def __getattr__(self, name):
                return getattr(OpenEXR, name)

            def File(self, *args, **kwargs):  # noqa: N802 — mirrors the binding
                opens.append(bool(kwargs.get("header_only")))
                return OpenEXR.File(*args, **kwargs)

        monkeypatch.setattr(exr_decode, "_load_openexr", lambda: _SpyOpenEXR())
        with pytest.raises(DeepBudgetExceededError):
            decode_exr(path, max_deep_pixels=2)
        assert opens == [True], "pixel data was read before the budget was enforced"


class TestErrors:
    def test_non_exr_file_raises(self, tmp_path):
        bogus = tmp_path / "not.exr"
        bogus.write_bytes(b"definitely not an exr")
        with pytest.raises((ExrDecodeError, OSError, RuntimeError, OpenEXR.error)):
            decode_exr(str(bogus))
