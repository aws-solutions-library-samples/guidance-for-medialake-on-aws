"""Photoshop PSD/PSB decode tests.

PSB is the reason this module exists: Pillow's PSD reader is version-1 only, so a
PSB could classify as an image (libmagic reports the same MIME as PSD) yet have no
decoder behind it.
"""

from __future__ import annotations

import struct

import numpy as np
import pytest

from psd_decode import PSD_EXTENSIONS, PsdDecodeError, decode_psd, is_psd_bytes


def build_photoshop(
    version: int,
    *,
    width: int = 8,
    height: int = 5,
    channels: int = 3,
    depth: int = 8,
    colour_mode: int = 3,
    values: tuple[int, ...] = (210, 120, 50),
) -> bytes:
    """Build a minimal layerless Photoshop file. version 1 == PSD, 2 == PSB.

    The structural difference that matters: PSB widens the layer-and-mask
    information length field from 4 bytes to 8.
    """
    out = bytearray(b"8BPS")
    out += struct.pack(">H", version)
    out += b"\0" * 6  # reserved
    out += struct.pack(">H", channels)
    out += struct.pack(">I", height)
    out += struct.pack(">I", width)
    out += struct.pack(">H", depth)
    out += struct.pack(">H", colour_mode)
    out += struct.pack(">I", 0)  # colour mode data
    out += struct.pack(">I", 0)  # image resources
    out += struct.pack(">Q" if version == 2 else ">I", 0)  # layer + mask info
    out += struct.pack(">H", 0)  # compression: raw
    for value in values[:channels]:
        if depth == 8:
            out += bytes([value]) * (width * height)
        else:
            out += struct.pack(">H", value * 257) * (width * height)
    return bytes(out)


class TestMagic:
    def test_detects_8bps(self):
        assert is_psd_bytes(b"8BPS\x00\x01rest")

    def test_rejects_other(self):
        assert not is_psd_bytes(b"\x89PNG\r\n")
        assert not is_psd_bytes(b"")

    def test_both_extensions_routed(self):
        assert PSD_EXTENSIONS == {"psd", "psb"}


class TestDecode:
    @pytest.mark.parametrize(("label", "version"), [("PSD", 1), ("PSB", 2)])
    def test_decodes_both_variants(self, label, version):
        decoded = decode_psd(build_photoshop(version))
        assert decoded.pixels.shape == (5, 8, 3)
        assert decoded.pixels.dtype == np.uint8
        assert decoded.pixels[0, 0].tolist() == [210, 120, 50], label

    def test_reports_variant_and_version(self):
        assert decode_psd(build_photoshop(1)).info["psd_variant"] == "psd"
        psb = decode_psd(build_photoshop(2)).info
        assert psb["psd_variant"] == "psb"
        assert psb["psd_version"] == 2

    def test_reports_header_facts(self):
        info = decode_psd(build_photoshop(1, width=12, height=7)).info
        assert info["psd_width"] == 12
        assert info["psd_height"] == 7
        assert info["psd_channels"] == 3
        assert info["psd_depth"] == 8
        assert info["psd_layer_count"] == 0
        assert "RGB" in info["psd_color_mode"]

    def test_prefers_the_embedded_composite(self):
        """topil() reads Photoshop's own flattened preview — no layer re-render.

        That is what keeps the heavy psd-tools [composite] extras unnecessary.
        """
        assert decode_psd(build_photoshop(1)).info["psd_image_source"] == "embedded_composite"

    def test_greyscale_source_expands_to_three_channels(self):
        decoded = decode_psd(build_photoshop(1, channels=1, colour_mode=1, values=(90,)))
        assert decoded.pixels.shape == (5, 8, 3)
        assert decoded.pixels[0, 0].tolist() == [90, 90, 90]

    def test_16_bit_source_is_normalised_to_8_bit(self):
        decoded = decode_psd(build_photoshop(1, depth=16))
        assert decoded.pixels.dtype == np.uint8
        assert decoded.pixels.shape == (5, 8, 3)

    def test_larger_geometry(self):
        decoded = decode_psd(build_photoshop(2, width=40, height=24))
        assert decoded.pixels.shape == (24, 40, 3)


class TestErrors:
    def test_garbage_raises(self):
        with pytest.raises(PsdDecodeError):
            decode_psd(b"not a photoshop file at all")

    def test_empty_raises(self):
        with pytest.raises(PsdDecodeError):
            decode_psd(b"")

    def test_truncated_header_raises(self):
        with pytest.raises(PsdDecodeError):
            decode_psd(b"8BPS\x00\x01")
