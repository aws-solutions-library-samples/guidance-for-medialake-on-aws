"""DPX decode tests, built on synthesized SMPTE 268M files.

Nothing in the container can read DPX, so this module is the only implementation —
which makes byte-exact round-trip assertions the point rather than a nicety.
"""

from __future__ import annotations

import struct

import numpy as np
import pytest

from dpx_decode import DpxDecodeError, decode_dpx, is_dpx_bytes

HEADER_BYTES = 2048


def _pack_components(values: np.ndarray, *, bit_size: int, packing: int, big_endian: bool) -> bytes:
    """Inverse of the decoder's component unpacking, for building fixtures."""
    prefix = ">" if big_endian else "<"
    flat = np.asarray(values, dtype=np.uint32).reshape(-1)

    if bit_size == 8:
        return flat.astype(np.uint8).tobytes()
    if bit_size == 16:
        return flat.astype(f"{prefix}u2").tobytes()
    if bit_size == 12 and packing in (1, 2):
        shifted = (flat << 4) if packing == 1 else flat
        return shifted.astype(f"{prefix}u2").tobytes()
    if bit_size == 10 and packing in (1, 2):
        padded = np.zeros(((flat.size + 2) // 3) * 3, dtype=np.uint32)
        padded[: flat.size] = flat
        triples = padded.reshape(-1, 3)
        shifts = (22, 12, 2) if packing == 1 else (20, 10, 0)
        words = np.zeros(triples.shape[0], dtype=np.uint32)
        for index, shift in enumerate(shifts):
            words |= (triples[:, index] & 0x3FF) << shift
        return words.astype(f"{prefix}u4").tobytes()
    raise AssertionError(f"fixture builder cannot pack {bit_size}/{packing}")


def build_dpx(
    pixels: np.ndarray,
    *,
    descriptor: int = 50,
    bit_size: int = 10,
    packing: int = 1,
    encoding: int = 0,
    transfer: int = 2,
    big_endian: bool = True,
    ref_low: int = 0,
    ref_high: int = 1023,
    eol_padding: int = 0,
    element_data_offset: int | None = None,
) -> bytes:
    """Build a minimal but valid DPX file around ``pixels`` (H, W, C) code values."""
    height, width = pixels.shape[:2]
    prefix = ">" if big_endian else "<"
    header = bytearray(b"\0" * HEADER_BYTES)

    header[0:4] = b"SDPX" if big_endian else b"XPDS"
    struct.pack_into(f"{prefix}I", header, 4, HEADER_BYTES)  # image data offset
    struct.pack_into(f"{prefix}H", header, 768, 0)  # orientation
    struct.pack_into(f"{prefix}H", header, 770, 1)  # element count
    struct.pack_into(f"{prefix}I", header, 772, width)
    struct.pack_into(f"{prefix}I", header, 776, height)

    element = 780
    struct.pack_into(f"{prefix}I", header, element + 0, 0)  # data sign
    struct.pack_into(f"{prefix}I", header, element + 4, ref_low)
    struct.pack_into(f"{prefix}I", header, element + 12, ref_high)
    header[element + 20] = descriptor
    header[element + 21] = transfer
    header[element + 22] = 0
    header[element + 23] = bit_size
    struct.pack_into(f"{prefix}H", header, element + 24, packing)
    struct.pack_into(f"{prefix}H", header, element + 26, encoding)
    struct.pack_into(
        f"{prefix}I",
        header,
        element + 28,
        HEADER_BYTES if element_data_offset is None else element_data_offset,
    )
    struct.pack_into(f"{prefix}I", header, element + 32, eol_padding)

    if eol_padding:
        raster = b"".join(
            _pack_components(pixels[row], bit_size=bit_size, packing=packing, big_endian=big_endian)
            + b"\0" * eol_padding
            for row in range(height)
        )
    else:
        raster = _pack_components(pixels, bit_size=bit_size, packing=packing, big_endian=big_endian)
    return bytes(header) + raster


class TestMagic:
    def test_big_endian(self):
        assert is_dpx_bytes(b"SDPX....")

    def test_little_endian(self):
        assert is_dpx_bytes(b"XPDS....")

    def test_rejects_other(self):
        assert not is_dpx_bytes(b"\x89PNG\r\n")


class TestRoundTrip:
    @pytest.mark.parametrize(
        ("bit_size", "packing"),
        [(8, 0), (10, 1), (10, 2), (12, 1), (12, 2), (16, 0)],
    )
    def test_rgb_values_round_trip(self, bit_size, packing):
        max_code = (1 << bit_size) - 1
        pixels = np.array(
            [[[0, max_code // 2, max_code], [max_code, 0, max_code // 4]]],
            dtype=np.uint32,
        )
        decoded = decode_dpx(build_dpx(pixels, bit_size=bit_size, packing=packing, transfer=4))
        assert decoded.rgb.shape == (1, 2, 3)
        expected = pixels.astype(np.float32) / max_code
        assert np.allclose(decoded.rgb, expected, atol=1e-6)
        assert decoded.alpha is None
        assert decoded.info["dpx_bit_size"] == bit_size

    @pytest.mark.parametrize("element_offset", [0, 0xFFFFFFFF])
    def test_unset_element_offset_falls_back_to_image_offset(self, element_offset):
        """DPX fills unset u32 fields with all-ones, so 0xFFFFFFFF means "undefined"
        — not an offset 4 GB into the file. Both spellings of "not specified" must
        fall back to the file's image data offset."""
        pixels = np.array([[[1023, 0, 512]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, transfer=4, element_data_offset=element_offset))
        assert np.allclose(decoded.rgb[0, 0], [1.0, 0.0, 512 / 1023], atol=1e-6)

    def test_little_endian_16bit(self):
        pixels = np.array([[[1000, 2000, 3000]]], dtype=np.uint32)
        decoded = decode_dpx(
            build_dpx(pixels, bit_size=16, packing=0, big_endian=False, transfer=4)
        )
        assert np.allclose(decoded.rgb[0, 0] * 65535, [1000, 2000, 3000], atol=1)
        assert decoded.info["dpx_big_endian"] is False

    def test_rgba_alpha_split_out(self):
        pixels = np.array([[[1023, 0, 0, 512]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, descriptor=51, transfer=4))
        assert decoded.rgb.shape == (1, 1, 3)
        assert decoded.alpha is not None
        assert float(decoded.alpha[0, 0]) == pytest.approx(512 / 1023, abs=1e-4)

    def test_abgr_is_reordered_to_rgba(self):
        # Stored A,B,G,R -> decoder must present R,G,B (+A).
        pixels = np.array([[[100, 200, 300, 400]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, descriptor=52, transfer=4))
        assert decoded.rgb[0, 0].tolist() == pytest.approx(
            [400 / 1023, 300 / 1023, 200 / 1023], abs=1e-4
        )
        assert float(decoded.alpha[0, 0]) == pytest.approx(100 / 1023, abs=1e-4)

    def test_luma_replicated_to_rgb(self):
        pixels = np.array([[[512], [1023]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, descriptor=6, transfer=4))
        assert decoded.rgb.shape == (1, 2, 3)
        assert decoded.rgb[0, 0, 0] == pytest.approx(decoded.rgb[0, 0, 2])

    def test_multi_row_geometry(self):
        pixels = np.arange(3 * 4 * 3, dtype=np.uint32).reshape(3, 4, 3)
        decoded = decode_dpx(build_dpx(pixels, transfer=4))
        assert decoded.rgb.shape == (3, 4, 3)
        assert np.allclose(decoded.rgb, pixels.astype(np.float32) / 1023, atol=1e-6)

    def test_end_of_line_padding_does_not_skew(self):
        """Row padding must be skipped, or every row shifts progressively."""
        pixels = np.arange(2 * 3 * 3, dtype=np.uint32).reshape(2, 3, 3)
        decoded = decode_dpx(build_dpx(pixels, bit_size=8, packing=0, transfer=4, eol_padding=3))
        assert np.allclose(decoded.rgb, pixels.astype(np.float32) / 255, atol=1e-6)


class TestTransferCharacteristics:
    def test_log_maps_reference_points(self):
        """Cineon log: ref white -> 1.0 linear, ref black -> 0.0."""
        # One row of three single-component (luma) pixels.
        pixels = np.array([[[95], [685], [1023]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, descriptor=6, transfer=1, ref_low=95, ref_high=685))
        assert decoded.info["dpx_log_encoded"] is True
        assert decoded.is_linear is True
        channel = decoded.rgb[0, :, 0]
        assert float(channel[0]) == pytest.approx(0.0, abs=1e-5)
        assert float(channel[1]) == pytest.approx(1.0, abs=1e-3)
        assert float(channel[2]) > 1.0, "above ref white must exceed 1.0 (HDR headroom)"

    def test_log_is_monotonic(self):
        codes = np.arange(0, 1024, 64, dtype=np.uint32).reshape(1, -1, 1)
        decoded = decode_dpx(build_dpx(codes, descriptor=6, transfer=1, ref_low=95, ref_high=685))
        channel = decoded.rgb[0, :, 0]
        assert np.all(np.diff(channel) >= 0), "log curve must never invert"
        # Codes at or below reference black legitimately clamp to 0; everything
        # above it must be strictly increasing.
        above_black = channel[codes.reshape(-1) > 95]
        assert np.all(np.diff(above_black) > 0)

    def test_linear_transfer_flagged_for_tone_mapping(self):
        pixels = np.array([[[512, 512, 512]]], dtype=np.uint32)
        assert decode_dpx(build_dpx(pixels, transfer=2)).is_linear is True

    def test_video_transfer_is_display_referred(self):
        pixels = np.array([[[512, 512, 512]]], dtype=np.uint32)
        assert decode_dpx(build_dpx(pixels, transfer=6)).is_linear is False

    def test_bogus_reference_points_fall_back_to_defaults(self):
        """A ref range that is inverted/too narrow must not produce a broken image."""
        pixels = np.array([[[685]]], dtype=np.uint32)
        decoded = decode_dpx(build_dpx(pixels, descriptor=6, transfer=1, ref_low=900, ref_high=800))
        assert float(decoded.rgb[0, 0, 0]) == pytest.approx(1.0, abs=1e-3)


class TestErrors:
    def test_bad_magic(self):
        with pytest.raises(DpxDecodeError, match="bad magic"):
            decode_dpx(b"NOPE" + b"\0" * 4000)

    def test_cineon_gets_explicit_message(self):
        with pytest.raises(DpxDecodeError, match="Cineon"):
            decode_dpx(b"\x80\x2a\x5f\xd7" + b"\0" * 4000)

    def test_rle_unsupported(self):
        pixels = np.array([[[1, 2, 3]]], dtype=np.uint32)
        with pytest.raises(DpxDecodeError, match="RLE"):
            decode_dpx(build_dpx(pixels, encoding=1))

    def test_unsupported_descriptor(self):
        pixels = np.array([[[1, 2, 3]]], dtype=np.uint32)
        with pytest.raises(DpxDecodeError, match="descriptor"):
            decode_dpx(build_dpx(pixels, descriptor=100))

    def test_unsupported_bit_size(self):
        pixels = np.array([[[1, 2, 3]]], dtype=np.uint32)
        data = bytearray(build_dpx(pixels))
        data[780 + 23] = 1  # 1-bit
        with pytest.raises(DpxDecodeError, match="bit size"):
            decode_dpx(bytes(data))

    def test_truncated_raster(self):
        pixels = np.arange(4 * 4 * 3, dtype=np.uint32).reshape(4, 4, 3)
        data = build_dpx(pixels)
        with pytest.raises(DpxDecodeError, match="Truncated"):
            decode_dpx(data[: HEADER_BYTES + 8])

    def test_too_small(self):
        with pytest.raises(DpxDecodeError, match="too small"):
            decode_dpx(b"SDPX")

    def test_zero_dimensions(self):
        pixels = np.array([[[1, 2, 3]]], dtype=np.uint32)
        data = bytearray(build_dpx(pixels))
        struct.pack_into(">I", data, 772, 0)
        with pytest.raises(DpxDecodeError, match="dimensions"):
            decode_dpx(bytes(data))
