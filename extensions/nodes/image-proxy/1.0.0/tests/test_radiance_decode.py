"""Radiance HDR (RGBE) decode tests, built on synthesized files.

Like DPX, there is no other implementation in the container, so these assert exact
RGBE -> linear reconstruction as well as the RLE and orientation handling.
"""

from __future__ import annotations

import numpy as np
import pytest

from radiance_decode import (
    RadianceDecodeError,
    decode_radiance,
    is_radiance_bytes,
)


def linear_to_rgbe(rgb: np.ndarray) -> np.ndarray:
    """Encode ``(H, W, 3)`` linear float into RGBE, mirroring the decoder."""
    height, width = rgb.shape[:2]
    out = np.zeros((height, width, 4), dtype=np.uint8)
    peak = rgb.max(axis=2)
    nonzero = peak > 1e-32
    exponent = np.zeros((height, width), dtype=np.int32)
    mantissa_scale = np.zeros((height, width), dtype=np.float32)
    frac, exp = np.frexp(peak[nonzero])
    exponent[nonzero] = exp + 128
    mantissa_scale[nonzero] = (frac * 256.0) / peak[nonzero]
    for channel in range(3):
        out[:, :, channel] = np.clip(rgb[:, :, channel] * mantissa_scale, 0, 255).astype(np.uint8)
    out[:, :, 3] = exponent.astype(np.uint8)
    return out


def build_flat(rgbe: np.ndarray, *, resolution: str | None = None, extra: str = "") -> bytes:
    height, width = rgbe.shape[:2]
    line = resolution or f"-Y {height} +X {width}"
    header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n{extra}\n{line}\n".replace("\n\n", "\n")
    # Header must end with a blank line before the resolution line.
    header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n{extra}".rstrip("\n") + "\n\n" + line + "\n"
    return header.encode("latin-1") + rgbe.tobytes()


def _rle_component(values: np.ndarray) -> bytes:
    """Encode one scanline component using new-style Radiance RLE (literals only)."""
    out = bytearray()
    index = 0
    while index < values.size:
        chunk = values[index : index + 128]
        out.append(len(chunk))
        out.extend(chunk.tobytes())
        index += len(chunk)
    return bytes(out)


def build_rle(rgbe: np.ndarray) -> bytes:
    height, width = rgbe.shape[:2]
    header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y {height} +X {width}\n"
    body = bytearray()
    for row in range(height):
        body.extend(bytes([2, 2, (width >> 8) & 0xFF, width & 0xFF]))
        for component in range(4):
            body.extend(_rle_component(rgbe[row, :, component]))
    return header.encode("latin-1") + bytes(body)


def build_rle_runs(rgbe: np.ndarray) -> bytes:
    """RLE using run encoding (count > 128) for uniform scanlines."""
    height, width = rgbe.shape[:2]
    header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y {height} +X {width}\n"
    body = bytearray()
    for row in range(height):
        body.extend(bytes([2, 2, (width >> 8) & 0xFF, width & 0xFF]))
        for component in range(4):
            remaining = width
            offset = 0
            while remaining:
                run = min(remaining, 127)
                body.append(128 + run)
                body.append(int(rgbe[row, offset, component]))
                offset += run
                remaining -= run
    return header.encode("latin-1") + bytes(body)


class TestMagic:
    def test_radiance_signature(self):
        assert is_radiance_bytes(b"#?RADIANCE\n")

    def test_rgbe_signature(self):
        assert is_radiance_bytes(b"#?RGBE\n")

    def test_rejects_other(self):
        assert not is_radiance_bytes(b"\x89PNG")


class TestFlatDecode:
    def test_round_trip_linear_values(self):
        rgb = np.array(
            [[[0.5, 0.25, 0.125], [4.0, 2.0, 1.0]], [[0.0, 0.0, 0.0], [16.0, 8.0, 4.0]]],
            dtype=np.float32,
        )
        decoded = decode_radiance(build_flat(linear_to_rgbe(rgb)))
        assert decoded.rgb.shape == (2, 2, 3)
        # RGBE is lossy (8-bit shared-exponent mantissa), so allow ~1%.
        assert np.allclose(decoded.rgb, rgb, rtol=0.02, atol=1e-3)

    def test_hdr_headroom_preserved(self):
        rgb = np.full((1, 1, 3), 40.0, dtype=np.float32)
        decoded = decode_radiance(build_flat(linear_to_rgbe(rgb)))
        assert float(decoded.rgb.max()) > 30.0

    def test_zero_exponent_is_black(self):
        rgbe = np.zeros((1, 2, 4), dtype=np.uint8)
        rgbe[0, 0] = [255, 255, 255, 0]  # exponent 0 -> exactly black
        decoded = decode_radiance(build_flat(rgbe))
        assert float(decoded.rgb[0, 0].sum()) == 0.0

    def test_reports_format(self):
        rgbe = np.zeros((1, 1, 4), dtype=np.uint8)
        decoded = decode_radiance(build_flat(rgbe))
        assert decoded.info["radiance_format"] == "32-bit_rle_rgbe"
        assert decoded.info["radiance_rle"] is False

    def test_exposure_variable_is_divided_out(self):
        rgb = np.full((1, 1, 3), 2.0, dtype=np.float32)
        plain = decode_radiance(build_flat(linear_to_rgbe(rgb)))
        exposed = decode_radiance(build_flat(linear_to_rgbe(rgb), extra="EXPOSURE=2.0"))
        assert exposed.info["radiance_exposure"] == pytest.approx(2.0)
        assert float(exposed.rgb[0, 0, 0]) == pytest.approx(
            float(plain.rgb[0, 0, 0]) / 2.0, rel=1e-4
        )

    def test_invalid_exposure_ignored(self):
        rgbe = np.zeros((1, 1, 4), dtype=np.uint8)
        decoded = decode_radiance(build_flat(rgbe, extra="EXPOSURE=notanumber"))
        assert "radiance_exposure" not in decoded.info


class TestRleDecode:
    def test_literal_runs(self):
        rng = np.random.default_rng(11)
        rgbe = rng.integers(0, 255, size=(4, 20, 4), dtype=np.uint8)
        flat = decode_radiance(build_flat(rgbe))
        rle = decode_radiance(build_rle(rgbe))
        assert rle.info["radiance_rle"] is True
        assert np.allclose(flat.rgb, rle.rgb)

    def test_repeat_runs(self):
        rgbe = np.zeros((3, 16, 4), dtype=np.uint8)
        rgbe[:, :] = [200, 100, 50, 130]
        decoded = decode_radiance(build_rle_runs(rgbe))
        assert decoded.rgb.shape == (3, 16, 3)
        assert np.allclose(decoded.rgb, decoded.rgb[0, 0], rtol=1e-6)

    def test_wide_scanline_uses_rle(self):
        rgbe = np.zeros((2, 300, 4), dtype=np.uint8)
        rgbe[:, :] = [10, 20, 30, 128]
        decoded = decode_radiance(build_rle(rgbe))
        assert decoded.rgb.shape == (2, 300, 3)


class TestOrientation:
    def test_flipped_vertical(self):
        rgbe = np.zeros((2, 2, 4), dtype=np.uint8)
        rgbe[0, :] = [255, 0, 0, 128]
        rgbe[1, :] = [0, 0, 255, 128]
        normal = decode_radiance(build_flat(rgbe, resolution="-Y 2 +X 2"))
        flipped = decode_radiance(build_flat(rgbe, resolution="+Y 2 +X 2"))
        assert np.allclose(flipped.rgb[0], normal.rgb[1])
        assert np.allclose(flipped.rgb[1], normal.rgb[0])

    def test_flipped_horizontal(self):
        rgbe = np.zeros((1, 2, 4), dtype=np.uint8)
        rgbe[0, 0] = [255, 0, 0, 128]
        rgbe[0, 1] = [0, 0, 255, 128]
        normal = decode_radiance(build_flat(rgbe, resolution="-Y 1 +X 2"))
        flipped = decode_radiance(build_flat(rgbe, resolution="-Y 1 -X 2"))
        assert np.allclose(flipped.rgb[0, 0], normal.rgb[0, 1])

    def test_transposed_axes(self):
        rgbe = np.zeros((3, 2, 4), dtype=np.uint8)
        rgbe[:, :] = [128, 128, 128, 128]
        decoded = decode_radiance(build_flat(rgbe, resolution="+X 3 -Y 2"))
        assert decoded.rgb.shape == (2, 3, 3)


class TestErrors:
    def test_bad_magic(self):
        with pytest.raises(RadianceDecodeError, match="bad magic"):
            decode_radiance(b"not radiance at all\n\n-Y 1 +X 1\n")

    def test_missing_blank_line(self):
        with pytest.raises(RadianceDecodeError, match="blank line"):
            decode_radiance(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n")

    def test_unsupported_resolution_line(self):
        rgbe = np.zeros((1, 1, 4), dtype=np.uint8)
        with pytest.raises(RadianceDecodeError, match="resolution line"):
            decode_radiance(build_flat(rgbe, resolution="-Z 1 +X 1"))

    def test_truncated_flat_data(self):
        # Short data falls through to the old-style RLE reader, which reports the
        # truncation once it runs out of pixels.
        rgbe = np.zeros((4, 4, 4), dtype=np.uint8)
        data = build_flat(rgbe)
        with pytest.raises(RadianceDecodeError, match="Truncated"):
            decode_radiance(data[:-20])

    def test_truncated_rle_data(self):
        rgbe = np.zeros((4, 16, 4), dtype=np.uint8)
        data = build_rle(rgbe)
        with pytest.raises(RadianceDecodeError, match="Truncated|overruns"):
            decode_radiance(data[:-30])


class TestOldStyleRle:
    """Pre-1991 run encoding: an RGB of exactly (1,1,1) repeats the previous pixel."""

    @staticmethod
    def _build(rows: int, cols: int, stream: bytes) -> bytes:
        header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y {rows} +X {cols}\n"
        return header.encode("latin-1") + stream

    def test_run_repeats_previous_pixel(self):
        # One red pixel, then a run marker repeating it 3 more times = 4 pixels.
        stream = bytes([200, 0, 0, 130]) + bytes([1, 1, 1, 3])
        decoded = decode_radiance(self._build(1, 4, stream))
        assert decoded.rgb.shape == (1, 4, 3)
        assert np.allclose(decoded.rgb[0, 0], decoded.rgb[0, 3])
        assert float(decoded.rgb[0, 0, 0]) > 0.0

    def test_dark_pixel_is_not_mistaken_for_a_run(self):
        """A legitimate (1,1,1) pixel in FLAT data must stay a pixel."""
        rgbe = np.zeros((1, 2, 4), dtype=np.uint8)
        rgbe[0, 0] = [1, 1, 1, 128]
        rgbe[0, 1] = [255, 255, 255, 128]
        decoded = decode_radiance(build_flat(rgbe))
        assert decoded.rgb.shape == (1, 2, 3)
        assert float(decoded.rgb[0, 0].max()) > 0.0
        assert float(decoded.rgb[0, 1].max()) > float(decoded.rgb[0, 0].max())

    def test_truncated_old_rle_raises(self):
        stream = bytes([200, 0, 0, 130])
        with pytest.raises(RadianceDecodeError, match="Truncated"):
            decode_radiance(self._build(1, 8, stream))
