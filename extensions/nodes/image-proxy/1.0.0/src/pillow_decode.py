"""Pillow-backed decoding for the formats libvips cannot open.

The ``pyvips-binary`` wheel ships a deliberately lean libvips: verified absent are
loaders for JPEG 2000, JPEG XL, BMP, TGA, PSD, DDS, SGI, PCX, ICO, the PBM/PGM/PPM
family and ImageMagick (which is what libvips would otherwise delegate those to).
Several of those extensions were already being classified as images, so their
pipelines could only fail. Pillow fills the gap with pure wheels — including
JPEG 2000 (bundled OpenJPEG) and JPEG XL via ``pillow-jxl-plugin``.

This is a *fallback*: libvips still handles JPEG/PNG/WebP/TIFF/GIF/HEIF/AVIF because
its shrink-on-load is dramatically faster and lighter for large images.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "PILLOW_ONLY_EXTENSIONS",
    "DecodedPillow",
    "PillowDecodeError",
    "decode_with_pillow",
    "to_8bit_rgb",
]

# Extensions that ONLY Pillow can open in this container. Routed to Pillow first
# rather than paying for a guaranteed libvips failure.
PILLOW_ONLY_EXTENSIONS = frozenset(
    {
        # JPEG 2000 family
        "jp2",
        "j2k",
        "j2c",
        "jpc",
        "jpf",
        "jpx",
        # JPEG XL
        "jxl",
        # Windows / legacy raster
        "bmp",
        "dib",
        "ico",
        "cur",
        "pcx",
        "dcx",
        "msp",
        # Truevision Targa
        "tga",
        "icb",
        "vda",
        "vst",
        # Silicon Graphics
        "sgi",
        "rgb",
        "rgba",
        "bw",
        # Netpbm family
        "pbm",
        "pgm",
        "ppm",
        "pnm",
        "pfm",
        # Other
        "dds",
        # NOTE: "psd"/"psb" are NOT here — they route to psd_decode (psd-tools),
        # because Pillow's PSD reader handles version 1 only and cannot open PSB.
        # Pillow remains the fallback for PSD if psd-tools fails.
        "xbm",
        "xpm",
        "qoi",
        "ras",
        "sun",
        "im",
        "pxr",
        "icns",
        "fits",
        "fit",
        "blp",
        "ftc",
        "ftu",
    }
)

# Pillow refuses images above ~89M pixels by default as a decompression-bomb
# guard. Raise it for legitimately large plates but keep a ceiling.
_MAX_PIXELS = 400_000_000


class PillowDecodeError(RuntimeError):
    """Raised when Pillow cannot decode the source bytes."""


@dataclass
class DecodedPillow:
    """An 8-bit raster decoded by Pillow."""

    pixels: np.ndarray
    info: dict[str, Any] = field(default_factory=dict)


def _load_pillow() -> tuple[Any, Any]:
    """Import Pillow, registering the JPEG XL plugin when available.

    Indirected for testability, matching ``_load_vips`` / ``_load_rawpy``.
    """
    from PIL import Image, ImageOps  # noqa: PLC0415

    try:
        # Importing the plugin is what registers the JXL opener with Pillow.
        import pillow_jxl  # noqa: F401, PLC0415
    except ImportError:  # pragma: no cover - plugin always present in the image
        pass

    Image.MAX_IMAGE_PIXELS = _MAX_PIXELS
    return Image, ImageOps


def to_8bit_rgb(image: Any, pil_image_module: Any) -> Any:
    """Normalise any Pillow mode into ``RGB`` or ``RGBA`` 8-bit.

    Shared with :mod:`psd_decode`, which gets a PIL image out of psd-tools and
    needs exactly the same normalisation (Photoshop files are routinely 16- or
    32-bit per channel).
    """
    mode = image.mode

    if mode in ("RGB", "RGBA"):
        return image
    if mode in ("L", "LA"):
        return image.convert("RGBA" if mode == "LA" else "RGB")
    if mode == "P":
        # Palettes can carry transparency; preserve it when present.
        target = "RGBA" if "transparency" in image.info else "RGB"
        return image.convert(target)
    if mode == "PA":
        return image.convert("RGBA")
    if mode in ("1", "CMYK", "YCbCr", "LAB", "HSV"):
        return image.convert("RGB")

    if mode in ("I", "I;16", "I;16B", "I;16L", "I;16N", "F"):
        # High-bit-depth single channel (16-bit PGM, FITS, DDS depth, ...).
        # Pillow's own convert("L") clips instead of scaling, so rescale from the
        # actual data range to keep the image visible.
        array = np.asarray(image).astype(np.float32)
        finite = array[np.isfinite(array)]
        if finite.size == 0:
            array = np.zeros_like(array)
            low, high = 0.0, 1.0
        else:
            low, high = float(finite.min()), float(finite.max())
        if high <= low:
            scaled = np.zeros(array.shape, dtype=np.uint8)
        else:
            normalised = (np.nan_to_num(array, nan=low) - low) / (high - low)
            scaled = (normalised * 255.0 + 0.5).clip(0, 255).astype(np.uint8)
        return pil_image_module.fromarray(scaled, mode="L").convert("RGB")

    return image.convert("RGB")


def decode_with_pillow(data: bytes) -> DecodedPillow:
    """Decode image bytes with Pillow into an 8-bit RGB/RGBA array.

    Args:
        data: Full source file contents.

    Returns:
        A :class:`DecodedPillow` whose ``pixels`` is ``(H, W, 3|4)`` uint8.

    Raises:
        PillowDecodeError: If Pillow cannot open or decode the bytes.
    """
    import io  # noqa: PLC0415

    Image, ImageOps = _load_pillow()

    try:
        with Image.open(io.BytesIO(data)) as image:
            source_format = image.format or ""
            source_mode = image.mode
            # PSD reports 0 when it has no layer records; normalise so the
            # reported count is never a nonsensical zero for a decodable image.
            frames = max(1, int(getattr(image, "n_frames", 1) or 1))

            # Multi-frame/multi-page sources (animated GIF, multi-page TIFF, ICO
            # with several sizes) proxy from the first frame.
            if frames > 1:
                image.seek(0)

            # Honour EXIF orientation the way libvips' thumbnail does, so a
            # rotated JPEG-ish source is not silently sideways.
            try:
                oriented = ImageOps.exif_transpose(image)
            except Exception:  # noqa: BLE001 — orientation is best-effort
                oriented = image
            working = oriented if oriented is not None else image

            converted = to_8bit_rgb(working, Image)
            pixels = np.asarray(converted)
            if pixels.ndim == 2:
                pixels = np.repeat(pixels[:, :, np.newaxis], 3, axis=2)
            pixels = np.ascontiguousarray(pixels, dtype=np.uint8)
    except PillowDecodeError:
        raise
    except Exception as exc:  # noqa: BLE001 — normalise every Pillow failure
        raise PillowDecodeError(f"Pillow could not decode source: {exc}") from exc

    return DecodedPillow(
        pixels=pixels,
        info={
            "pillow_format": source_format,
            "pillow_source_mode": source_mode,
            "pillow_frames": int(frames),
        },
    )
