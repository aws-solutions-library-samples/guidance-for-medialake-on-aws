"""Pillow fallback decode tests.

These assert that the formats libvips in this container CANNOT open really do decode
through Pillow — that is the entire reason the dependency exists.
"""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from pillow_decode import (
    PILLOW_ONLY_EXTENSIONS,
    PillowDecodeError,
    decode_with_pillow,
)


def encode(fmt: str, size=(20, 12), colour=(200, 100, 50), mode="RGB") -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, colour).save(buffer, format=fmt)
    return buffer.getvalue()


def _minimal_psd(width: int = 6, height: int = 4) -> bytes:
    """Build a valid layerless RGB PSD (Pillow cannot save PSD, so hand-build it)."""
    import struct

    out = bytearray(b"8BPS")
    out += struct.pack(">H", 1)  # version 1 (2 == PSB, unsupported by Pillow)
    out += b"\0" * 6  # reserved
    out += struct.pack(">H", 3)  # channels
    out += struct.pack(">I", height)
    out += struct.pack(">I", width)
    out += struct.pack(">H", 8)  # bit depth
    out += struct.pack(">H", 3)  # colour mode: RGB
    out += struct.pack(">I", 0)  # colour mode data length
    out += struct.pack(">I", 0)  # image resources length
    out += struct.pack(">I", 0)  # layer + mask info length
    out += struct.pack(">H", 0)  # compression: raw
    for value in (200, 100, 40):  # planar R, G, B
        out += bytes([value]) * (width * height)
    return bytes(out)


class TestFormatsLibvipsCannotOpen:
    @pytest.mark.parametrize(
        "fmt",
        ["BMP", "TGA", "PPM", "JPEG2000", "DDS", "SGI", "PCX", "QOI"],
    )
    def test_decodes(self, fmt):
        decoded = decode_with_pillow(encode(fmt))
        assert decoded.pixels.dtype == np.uint8
        assert decoded.pixels.shape[:2] == (12, 20)
        assert decoded.pixels.shape[2] in (3, 4)

    def test_jpeg_xl(self):
        """JXL was already classified as an image but had no decoder before this."""
        pytest.importorskip("pillow_jxl")
        decoded = decode_with_pillow(encode("JXL"))
        assert decoded.pixels.shape[:2] == (12, 20)

    def test_ico(self):
        decoded = decode_with_pillow(encode("ICO", size=(32, 32)))
        assert decoded.pixels.shape[2] in (3, 4)

    def test_reports_source_format(self):
        decoded = decode_with_pillow(encode("BMP"))
        assert decoded.info["pillow_format"] == "BMP"
        assert decoded.info["pillow_source_mode"] == "RGB"

    def test_psd_composite(self):
        """PSD is a raster image; Pillow reads the composite Photoshop embeds."""
        decoded = decode_with_pillow(_minimal_psd(width=6, height=4))
        assert decoded.pixels.shape == (4, 6, 3)
        assert decoded.info["pillow_format"] == "PSD"
        assert decoded.pixels[0, 0].tolist() == [200, 100, 40]

    def test_psd_frame_count_is_never_zero(self):
        """Pillow reports n_frames == 0 for a layerless PSD; 0 pages is nonsense."""
        assert decode_with_pillow(_minimal_psd()).info["pillow_frames"] == 1


class TestModeNormalisation:
    def test_greyscale_becomes_rgb(self):
        decoded = decode_with_pillow(encode("PNG", mode="L", colour=128))
        assert decoded.pixels.shape[2] == 3
        assert decoded.pixels[0, 0].tolist() == [128, 128, 128]

    def test_rgba_preserves_alpha(self):
        buffer = io.BytesIO()
        Image.new("RGBA", (8, 8), (10, 20, 30, 128)).save(buffer, format="PNG")
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape[2] == 4
        assert decoded.pixels[0, 0, 3] == 128

    def test_palette_with_transparency_becomes_rgba(self):
        buffer = io.BytesIO()
        image = Image.new("P", (8, 8))
        image.putpalette([0, 0, 0] + [255, 0, 0] * 255)
        image.info["transparency"] = 0
        image.save(buffer, format="PNG", transparency=0)
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape[2] == 4

    def test_cmyk_becomes_rgb(self):
        buffer = io.BytesIO()
        Image.new("CMYK", (8, 8), (0, 0, 0, 0)).save(buffer, format="TIFF")
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape[2] == 3

    def test_bilevel_becomes_rgb(self):
        buffer = io.BytesIO()
        Image.new("1", (8, 8), 1).save(buffer, format="PNG")
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape[2] == 3

    def test_16bit_greyscale_is_rescaled_not_clipped(self):
        """Pillow's own convert('L') would clip 16-bit data to 255; we rescale."""
        data = np.linspace(0, 65535, 64, dtype=np.uint16).reshape(8, 8)
        buffer = io.BytesIO()
        Image.fromarray(data).save(buffer, format="PNG")
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape == (8, 8, 3)
        # A full 0..65535 ramp must span the 8-bit range, not saturate.
        assert int(decoded.pixels.min()) == 0
        assert int(decoded.pixels.max()) == 255
        assert len(np.unique(decoded.pixels)) > 30

    def test_uniform_high_bit_depth_does_not_divide_by_zero(self):
        data = np.full((4, 4), 1234, dtype=np.uint16)
        buffer = io.BytesIO()
        Image.fromarray(data).save(buffer, format="PNG")
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape == (4, 4, 3)


class TestMultiFrame:
    def test_animated_gif_uses_first_frame(self):
        # Frames must differ or the GIF writer collapses them into one.
        frames = [
            Image.new("RGB", (8, 8), (255, 0, 0)),
            Image.new("RGB", (8, 8), (0, 0, 255)),
        ]
        buffer = io.BytesIO()
        frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:])
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.info["pillow_frames"] == 2
        assert decoded.pixels.shape[:2] == (8, 8)
        assert int(decoded.pixels[0, 0, 0]) > int(decoded.pixels[0, 0, 2])

    def test_multipage_tiff_uses_first_page(self):
        pages = [Image.new("RGB", (6, 4), (255, 0, 0)), Image.new("RGB", (6, 4), (0, 255, 0))]
        buffer = io.BytesIO()
        pages[0].save(buffer, format="TIFF", save_all=True, append_images=pages[1:])
        decoded = decode_with_pillow(buffer.getvalue())
        assert decoded.pixels.shape[:2] == (4, 6)
        assert decoded.pixels[0, 0].tolist()[:3] == [255, 0, 0]


class TestErrors:
    def test_garbage_raises_pillow_decode_error(self):
        with pytest.raises(PillowDecodeError):
            decode_with_pillow(b"not an image at all")

    def test_empty_raises(self):
        with pytest.raises(PillowDecodeError):
            decode_with_pillow(b"")


class TestExtensionRouting:
    def test_covers_the_known_libvips_gaps(self):
        """Guard: the formats verified missing from the libvips wheel must be routed."""
        for extension in ("jp2", "j2k", "jxl", "bmp", "tga", "dds", "ppm", "pgm"):
            assert extension in PILLOW_ONLY_EXTENSIONS

    def test_photoshop_is_left_to_psd_tools(self):
        """Pillow's PSD reader is version-1 only and cannot open PSB at all."""
        for extension in ("psd", "psb"):
            assert extension not in PILLOW_ONLY_EXTENSIONS

    def test_does_not_steal_libvips_fast_path_formats(self):
        """JPEG/PNG/WebP/TIFF/HEIF must stay on libvips' shrink-on-load."""
        for extension in ("jpg", "jpeg", "png", "webp", "tif", "tiff", "gif", "heic", "avif"):
            assert extension not in PILLOW_ONLY_EXTENSIONS
