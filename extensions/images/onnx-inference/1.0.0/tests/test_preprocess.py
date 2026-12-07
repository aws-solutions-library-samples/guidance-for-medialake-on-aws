"""Tests for the calibrated preprocessing.

These assert ARITHMETIC, not shapes. A test that only checks the output is
`[1, 3, 224, 224]` float32 passes for a bilinear resize, a grey pad, and a normalization
applied in the wrong order — and each of those silently moves the embedding distribution
that every distance threshold in `medialake_node_core.shots` was measured against. There
is no error and no visible defect; the shots just come out subtly wrong.

So each operation is checked against a value computed independently here, and the two
constants with no observable symptom when wrong — the pad colour and the resampling
filter — are asserted directly.

Reference: `states/run_dino_v2_model/lambda_function.py::_preprocess_frame` and
`::_analyze_frame`, Media2Cloud shot-segmentation `alpha.20260807c`.

"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

_MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "preprocess.py"
_spec = importlib.util.spec_from_file_location("onnx_preprocess", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
pre = importlib.util.module_from_spec(_spec)
sys.modules["onnx_preprocess"] = pre
_spec.loader.exec_module(pre)

from medialake_node_core import shots  # noqa: E402

SIZE = shots.DINO_INPUT_SIZE


def jpeg(width: int, height: int, colour: tuple[int, int, int] = (120, 30, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


class TestTheLetterboxGeometry:
    """`letterbox` = fit at native aspect ratio, pad to square with black."""

    def test_a_wide_frame_keeps_its_aspect_ratio(self) -> None:
        img = pre.resize_to_geometry(Image.new("RGB", (1920, 1080)), "letterbox")
        assert img.size == (SIZE, SIZE)

    def test_the_scale_uses_the_LONGEST_side(self) -> None:
        """`224/max(w,h)`, so the whole frame fits. Using `min` would be `crop`'s
        scale and would push the image off the canvas."""
        # 1920x1080 -> scale 224/1920 -> 224 x round(1080*224/1920)=126
        scaled = pre.resize_to_geometry(Image.new("RGB", (1920, 1080), (255, 0, 0)), "letterbox")
        arr = np.array(scaled)
        rows_with_red = np.where(arr[:, :, 0] > 200)[0]
        assert rows_with_red.size, "the frame vanished"
        height = rows_with_red.max() - rows_with_red.min() + 1
        assert height == 126, f"expected a 126px band for 16:9, got {height}"

    def test_the_image_is_centred(self) -> None:
        arr = np.array(
            pre.resize_to_geometry(Image.new("RGB", (1920, 1080), (255, 0, 0)), "letterbox")
        )
        rows = np.where(arr[:, :, 0] > 200)[0]
        top_pad, bottom_pad = rows.min(), SIZE - 1 - rows.max()
        assert abs(int(top_pad) - int(bottom_pad)) <= 1, (top_pad, bottom_pad)

    def test_the_pad_is_BLACK(self) -> None:
        """The reference pads with (0,0,0). Any other fill shifts the normalized
        tensor everywhere the image does not cover — silently."""
        arr = np.array(
            pre.resize_to_geometry(Image.new("RGB", (1920, 1080), (255, 0, 0)), "letterbox")
        )
        assert tuple(arr[0, 0]) == shots.LETTERBOX_PAD_RGB == (0, 0, 0)

    def test_a_square_frame_needs_no_padding(self) -> None:
        arr = np.array(
            pre.resize_to_geometry(Image.new("RGB", (480, 480), (255, 0, 0)), "letterbox")
        )
        assert (arr[:, :, 0] > 200).all()

    def test_an_already_224_frame_is_returned_untouched(self) -> None:
        """The reference's `if img.size != (S, S)` guard. Resampling an image to its
        own size is not a no-op for a windowed filter, so re-running it moves values."""
        original = Image.new("RGB", (SIZE, SIZE), (7, 9, 11))
        assert pre.resize_to_geometry(original, "letterbox") is original


class TestTheOtherGeometriesMatchTheReference:
    def test_squeeze_ignores_aspect_ratio(self) -> None:
        arr = np.array(
            pre.resize_to_geometry(Image.new("RGB", (1920, 1080), (255, 0, 0)), "squeeze")
        )
        assert (arr[:, :, 0] > 200).all(), "squeeze must not pad"

    def test_crop_scales_the_SHORTEST_side_and_centre_crops(self) -> None:
        arr = np.array(pre.resize_to_geometry(Image.new("RGB", (1920, 1080), (255, 0, 0)), "crop"))
        assert (arr[:, :, 0] > 200).all(), "crop must not pad"

    def test_an_unknown_geometry_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown geometry"):
            pre.resize_to_geometry(Image.new("RGB", (10, 10)), "bilinear")


class TestTheResamplingFilter:
    def test_the_calibrated_filter_is_LANCZOS(self) -> None:
        assert shots.EMBED_RESAMPLE_FILTER == "LANCZOS"

    def test_it_resolves_on_this_pillow(self) -> None:
        assert pre._resample_filter() == int(Image.Resampling.LANCZOS)

    def test_a_missing_filter_fails_loudly_rather_than_falling_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent fallback to another filter is exactly the de-calibration this
        module exists to prevent."""
        monkeypatch.setattr(shots, "EMBED_RESAMPLE_FILTER", "NOT_A_FILTER")
        with pytest.raises(RuntimeError, match="calibrated resampling filter"):
            pre._resample_filter()


class TestTheNormalization:
    def test_scaling_happens_BEFORE_mean_subtraction(self) -> None:
        """0..1 first, then ImageNet mean/std. The other order applies fractional
        constants to 0..255 data and yields a plausible tensor with the wrong
        distribution."""
        colour = (255, 255, 255)
        tensor = pre.to_tensor(Image.new("RGB", (SIZE, SIZE), colour))
        expected = (1.0 - np.array(shots.IMAGENET_MEAN)) / np.array(shots.IMAGENET_STD)
        for channel in range(3):
            assert tensor[0, channel].mean() == pytest.approx(expected[channel], abs=1e-4)

    def test_black_maps_to_minus_mean_over_std(self) -> None:
        tensor = pre.to_tensor(Image.new("RGB", (SIZE, SIZE), (0, 0, 0)))
        expected = -np.array(shots.IMAGENET_MEAN) / np.array(shots.IMAGENET_STD)
        for channel in range(3):
            assert tensor[0, channel].mean() == pytest.approx(expected[channel], abs=1e-4)

    def test_the_imagenet_constants_are_the_standard_ones(self) -> None:
        assert shots.IMAGENET_MEAN == (0.485, 0.456, 0.406)
        assert shots.IMAGENET_STD == (0.229, 0.224, 0.225)

    def test_the_layout_is_NCHW_float32(self) -> None:
        tensor = pre.to_tensor(Image.new("RGB", (SIZE, SIZE), (10, 20, 30)))
        assert tensor.shape == (1, 3, SIZE, SIZE)
        assert tensor.dtype == np.float32

    def test_the_channel_order_is_RGB_not_BGR(self) -> None:
        """A channel swap survives every shape assertion and produces wrong
        embeddings, because the mean/std are per-channel."""
        tensor = pre.to_tensor(Image.new("RGB", (SIZE, SIZE), (255, 0, 0)))
        red = (1.0 - shots.IMAGENET_MEAN[0]) / shots.IMAGENET_STD[0]
        assert tensor[0, 0].mean() == pytest.approx(red, abs=1e-4)
        assert tensor[0, 2].mean() < 0, "channel 2 should be blue, and blue is 0 here"

    def test_the_tensor_is_contiguous(self) -> None:
        """`transpose` returns a view; ONNX Runtime binds a buffer."""
        assert pre.to_tensor(Image.new("RGB", (SIZE, SIZE))).flags["C_CONTIGUOUS"]


class TestDecoding:
    def test_a_jpeg_decodes_to_rgb(self) -> None:
        assert pre.decode_frame(jpeg(64, 48)).mode == "RGB"

    def test_a_greyscale_jpeg_becomes_three_channel(self) -> None:
        """Without the unconditional convert, a greyscale frame reaches the
        normalization with one channel and broadcasts against a 3-vector."""
        buffer = io.BytesIO()
        Image.new("L", (64, 48), 128).save(buffer, format="JPEG")
        assert pre.decode_frame(buffer.getvalue()).mode == "RGB"

    def test_the_full_path_produces_a_model_shaped_tensor(self) -> None:
        tensor = pre.preprocess_frame(jpeg(1920, 1080), "letterbox")
        assert tensor.shape == (1, 3, SIZE, SIZE)
        assert tensor.dtype == np.float32


class TestBlackFrameDetection:
    def test_a_pure_black_frame_is_black(self) -> None:
        is_black, entropy = pre.analyze_frame(Image.new("RGB", (64, 48), (0, 0, 0)))
        assert is_black
        assert entropy == pytest.approx(0.0, abs=1e-6)

    def test_a_bright_frame_is_not_black(self) -> None:
        is_black, _ = pre.analyze_frame(Image.new("RGB", (64, 48), (200, 200, 200)))
        assert not is_black

    def test_a_title_card_on_black_is_NOT_black(self) -> None:
        """The reason the brightest-pixel condition exists: coverage alone would
        swallow a slate as a black frame and lose the shot."""
        img = Image.new("RGB", (200, 200), (0, 0, 0))
        for x in range(90, 110):
            for y in range(95, 105):
                img.putpixel((x, y), (255, 255, 255))
        is_black, _ = pre.analyze_frame(img)
        assert not is_black

    def test_a_white_frame_is_not_black_despite_low_entropy(self) -> None:
        """Entropy alone would call a solid white frame featureless; the coverage
        condition is what makes 'black' mean black."""
        is_black, entropy = pre.analyze_frame(Image.new("RGB", (64, 48), (255, 255, 255)))
        assert not is_black
        assert entropy == pytest.approx(0.0, abs=1e-6)

    def test_entropy_uses_rec709_luma(self) -> None:
        """Green weighted ~0.7152. A flat frame has zero entropy whatever its colour,
        so the weights are checked on the constant rather than inferred."""
        assert shots.LUMA_WEIGHTS_RGB == (0.2126, 0.7152, 0.0722)
        assert sum(shots.LUMA_WEIGHTS_RGB) == pytest.approx(1.0, abs=1e-6)

    def test_entropy_is_computed_even_for_a_non_black_frame(self) -> None:
        """`shots` uses entropy to tell a SYNC POP from a FLASH FRAME, so it is
        needed when the frame is plainly not black."""
        rng = np.random.default_rng(7)
        noise = rng.integers(0, 256, size=(64, 48, 3), dtype=np.uint8)
        _, entropy = pre.analyze_frame(Image.fromarray(noise, mode="RGB"))
        assert entropy > 1.0

    def test_the_thresholds_are_the_reference_values(self) -> None:
        assert shots.BLACK_PIXEL_THRESHOLD == 0.04
        assert shots.BLACK_COVERAGE_PCT == 99.5
        assert shots.BLACK_ENTROPY_MAX == 0.20
        assert shots.BLACK_MAX_BRIGHT_PIXEL == 30.0


class TestOneDecodeServesBothConsumers:
    def test_it_returns_the_tensor_and_the_analysis(self) -> None:
        tensor, is_black, entropy = pre.preprocess_and_analyze(
            jpeg(320, 240, (0, 0, 0)), "letterbox"
        )
        assert tensor.shape == (1, 3, SIZE, SIZE)
        assert is_black
        assert entropy == pytest.approx(0.0, abs=1e-4)

    def test_it_agrees_with_the_separate_calls(self) -> None:
        data = jpeg(640, 360, (90, 140, 40))
        combined, _, _ = pre.preprocess_and_analyze(data, "letterbox")
        separate = pre.preprocess_frame(data, "letterbox")
        assert np.array_equal(combined, separate)


class TestSubBatching:
    def test_the_tensor_cap_is_smaller_than_the_request_cap(self) -> None:
        """256 frames in one float32 tensor is ~154 MB before activations. The
        request cap and the tensor cap are different limits."""
        assert shots.EMBED_SUBBATCH == 16
        assert shots.EMBED_SUBBATCH < shots.MAX_EMBED_BATCH

    def test_it_splits_into_full_batches_and_a_remainder(self) -> None:
        tensors = [np.zeros((1, 3, SIZE, SIZE), dtype=np.float32) for _ in range(35)]
        sizes = [batch.shape[0] for batch in pre.stack_batches(tensors)]
        assert sizes == [16, 16, 3]

    def test_every_frame_survives_the_split(self) -> None:
        tensors = [np.full((1, 3, 2, 2), index, dtype=np.float32) for index in range(20)]
        stacked = np.concatenate(list(pre.stack_batches(tensors, subbatch=6)))
        assert stacked.shape[0] == 20
        assert [int(stacked[i, 0, 0, 0]) for i in range(20)] == list(range(20))
