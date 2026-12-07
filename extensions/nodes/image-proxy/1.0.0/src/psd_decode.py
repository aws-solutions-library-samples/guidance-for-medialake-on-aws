"""Photoshop (PSD / PSB) decoding via psd-tools.

Pillow's PSD reader accepts **version 1 only**, so a PSB ("Photoshop Big", the
large-document variant, version 2 of the same ``8BPS`` container) raises
``UnidentifiedImageError``. That mattered because libmagic reports PSB as
``image/vnd.adobe.photoshop`` just like PSD, so a PSB already classified as an image
and its pipeline could only fail — the same trap PSD was in.

psd-tools (MIT) reads both. It is used deliberately in its **lean** configuration:

* :meth:`PSDImage.topil` returns the flattened composite Photoshop itself embeds
  ("Maximize PSD/PSB File Compatibility", on by default). That is exactly what a
  proxy wants, needs no layer re-rendering, and avoids psd-tools' ``[composite]``
  extras (scipy, scikit-image, aggdraw) entirely — those would add well over 100 MB.
* :meth:`PSDImage.composite` is the fallback for files saved without that embedded
  preview. Without the extras exotic blend modes degrade, which is an acceptable
  trade for a thumbnail and still far better than no proxy at all.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from pillow_decode import to_8bit_rgb

__all__ = [
    "PSD_EXTENSIONS",
    "PSD_MAGIC",
    "DecodedPsd",
    "PsdDecodeError",
    "decode_psd",
    "is_psd_bytes",
]

# Both variants share the ``8BPS`` signature; only the version word differs.
PSD_EXTENSIONS = frozenset({"psd", "psb"})
PSD_MAGIC = b"8BPS"

_VERSION_NAMES = {1: "psd", 2: "psb"}


class PsdDecodeError(RuntimeError):
    """Raised when no viewable image can be decoded from a PSD/PSB."""


@dataclass
class DecodedPsd:
    """An 8-bit raster decoded from a Photoshop file."""

    pixels: np.ndarray
    info: dict[str, Any] = field(default_factory=dict)


def _load_psd_tools() -> Any:
    """Import and return the ``psd_tools`` module (indirected for testability)."""
    import psd_tools  # noqa: PLC0415

    return psd_tools


def _load_pil_image() -> Any:
    from PIL import Image  # noqa: PLC0415

    return Image


def is_psd_bytes(data: bytes) -> bool:
    """Return True when ``data`` starts with the Photoshop ``8BPS`` signature."""
    return len(data) >= 4 and data[:4] == PSD_MAGIC


def _enum_name(value: Any) -> str | None:
    """Readable name for a psd-tools IntEnum (``RGB``), not its number."""
    if value is None:
        return None
    name = getattr(value, "name", None)
    return str(name) if name else str(value)


def decode_psd(data: bytes) -> DecodedPsd:
    """Decode a PSD or PSB into an 8-bit RGB/RGBA array.

    Args:
        data: Full file contents.

    Returns:
        A :class:`DecodedPsd` whose ``pixels`` is ``(H, W, 3|4)`` uint8, plus
        metadata recording which variant it was and where the image came from
        (embedded composite vs re-rendered layers).

    Raises:
        PsdDecodeError: If the file cannot be opened or yields no image.
    """
    psd_tools = _load_psd_tools()

    try:
        document = psd_tools.PSDImage.open(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 — normalise every psd-tools failure
        raise PsdDecodeError(f"psd-tools could not open the file: {exc}") from exc

    version = int(getattr(document, "version", 0) or 0)
    info: dict[str, Any] = {
        "psd_variant": _VERSION_NAMES.get(version, f"version_{version}"),
        "psd_version": version,
        "psd_width": int(document.width),
        "psd_height": int(document.height),
        "psd_channels": int(document.channels),
        "psd_depth": int(document.depth),
        # ColorMode is an IntEnum, and str() on those yields the NUMBER in Python
        # 3.11+ ("3"). The name ("RGB") is the useful value.
        "psd_color_mode": _enum_name(getattr(document, "color_mode", None)),
        "psd_layer_count": len(document),
    }

    # Prefer the composite Photoshop embedded; only re-render layers if absent.
    image = None
    try:
        image = document.topil()
    except Exception:  # noqa: BLE001 — fall through to compositing
        image = None
    source = "embedded_composite"

    if image is None:
        source = "layer_composite"
        try:
            image = document.composite()
        except Exception as exc:  # noqa: BLE001
            raise PsdDecodeError(
                "PSD/PSB has no embedded composite and its layers could not be "
                f"composited: {exc}. Re-save with 'Maximize PSD/PSB File "
                "Compatibility' enabled."
            ) from exc

    if image is None:
        raise PsdDecodeError("PSD/PSB yielded no image (no embedded composite and no layers)")

    info["psd_image_source"] = source

    converted = to_8bit_rgb(image, _load_pil_image())
    pixels = np.asarray(converted)
    if pixels.ndim == 2:
        pixels = np.repeat(pixels[:, :, np.newaxis], 3, axis=2)

    return DecodedPsd(pixels=np.ascontiguousarray(pixels, dtype=np.uint8), info=info)
