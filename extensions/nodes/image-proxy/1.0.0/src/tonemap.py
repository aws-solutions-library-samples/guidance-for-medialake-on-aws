"""Scene-linear (HDR) → display-referred sRGB conversion for proxy renditions.

EXR, Radiance HDR and log-encoded DPX carry **scene-linear** or **log** values
with no upper bound — a 1.0 is "diffuse white", not "the brightest pixel". Naively
clipping to 0-1 and calling it sRGB blows out every highlight, so an HDR source has
to be tone-mapped before it can be encoded into an 8-bit WebP proxy.

The curves here operate on linear RGB and return display-linear values in 0-1,
which :func:`srgb_encode` then converts with the sRGB OETF.

Alpha is never tone-mapped — it is a coverage value, not a light measurement, so it
is only clipped.
"""

from __future__ import annotations

import numpy as np

__all__ = [
    "TONE_MAPS",
    "DEFAULT_TONE_MAP",
    "display_referred_u8",
    "linear_to_srgb_u8",
    "srgb_encode",
    "tone_map_linear",
]

# ``half`` (float16) maxes out at 65504; +Inf is clamped to it rather than to 1.0
# so an infinite pixel still reads as "extremely bright" through the tone curve
# instead of silently becoming diffuse white.
_HALF_MAX = 65504.0

TONE_MAPS = ("aces", "reinhard", "none")

# ACES is the default because EXR is overwhelmingly a render/comp output in a
# scene-linear ACES-ish working space, and its highlight roll-off is what a
# compositor expects to see. "none" (straight clip) is available for EXRs that
# are already display-referred.
DEFAULT_TONE_MAP = "aces"


def _sanitize(linear: np.ndarray) -> np.ndarray:
    """Return a float32 copy with NaN/Inf removed and negatives clipped to 0.

    Renders legitimately contain NaN (division by zero in a shader) and negative
    values (out-of-gamut colours after a colour-space transform). Both break the
    tone curves, so they are neutralised up front.
    """
    out = np.asarray(linear, dtype=np.float32)
    out = np.nan_to_num(out, nan=0.0, posinf=_HALF_MAX, neginf=0.0)
    return np.maximum(out, 0.0, out=out)


def tone_map_linear(linear: np.ndarray, *, tone_map: str = DEFAULT_TONE_MAP) -> np.ndarray:
    """Map unbounded scene-linear values into display-linear 0-1.

    Args:
        linear: Scene-linear RGB (any shape).
        tone_map: One of :data:`TONE_MAPS`.

    Returns:
        float32 array in 0-1, same shape as the input.

    Raises:
        ValueError: If ``tone_map`` is not a known curve.
    """
    if tone_map not in TONE_MAPS:
        raise ValueError(f"Unknown tone_map {tone_map!r}; expected one of {TONE_MAPS}")

    x = _sanitize(linear)

    if tone_map == "none":
        return np.clip(x, 0.0, 1.0, out=x)

    if tone_map == "reinhard":
        # x / (1 + x) — never clips, but desaturates highlights heavily.
        return x / (1.0 + x)

    # Narkowicz 2015 ACES filmic fit: a cheap rational approximation of the ACES
    # RRT+ODT whose output is display-linear (so srgb_encode still applies).
    a, b, c, d, e = 2.51, 0.03, 2.43, 0.59, 0.14
    mapped = (x * (a * x + b)) / (x * (c * x + d) + e)
    return np.clip(mapped, 0.0, 1.0, out=mapped)


def srgb_encode(display_linear: np.ndarray) -> np.ndarray:
    """Apply the sRGB OETF to display-linear 0-1 values.

    Args:
        display_linear: float array in 0-1.

    Returns:
        float32 array in 0-1, sRGB-encoded.
    """
    x = np.clip(np.asarray(display_linear, dtype=np.float32), 0.0, 1.0)
    low = x * 12.92
    # np.power on exact 0 is fine, but guard anyway so no warning is emitted.
    high = 1.055 * np.power(np.maximum(x, 1e-8), 1.0 / 2.4) - 0.055
    return np.where(x <= 0.0031308, low, high).astype(np.float32)


def linear_to_srgb_u8(
    linear_rgb: np.ndarray,
    *,
    alpha: np.ndarray | None = None,
    tone_map: str = DEFAULT_TONE_MAP,
    exposure: float = 0.0,
) -> np.ndarray:
    """Convert scene-linear RGB(+alpha) into an 8-bit sRGB array.

    Args:
        linear_rgb: Scene-linear array, ``(H, W)`` greyscale or ``(H, W, 3)`` RGB.
        alpha: Optional ``(H, W)`` coverage in 0-1. When given, the result gains a
            4th channel and alpha is clipped but never tone-mapped.
        tone_map: One of :data:`TONE_MAPS`.
        exposure: Exposure adjustment in stops, applied before the tone curve.

    Returns:
        ``uint8`` array shaped ``(H, W, 1|3)`` — or ``(H, W, 2|4)`` when ``alpha``
        is supplied — ready to hand to libvips as an sRGB buffer.
    """
    linear = _sanitize(linear_rgb)
    if exposure:
        linear = linear * np.float32(2.0**exposure)

    encoded = srgb_encode(tone_map_linear(linear, tone_map=tone_map))
    if encoded.ndim == 2:
        encoded = encoded[:, :, np.newaxis]

    if alpha is not None:
        a = np.clip(np.asarray(alpha, dtype=np.float32), 0.0, 1.0)
        if a.ndim == 3:
            a = a[:, :, 0]
        encoded = np.concatenate([encoded, a[:, :, np.newaxis]], axis=2)

    # +0.5 for round-half-up instead of numpy's truncate-toward-zero cast.
    return (encoded * 255.0 + 0.5).clip(0, 255).astype(np.uint8)


def display_referred_u8(normalised_rgb: np.ndarray, alpha: np.ndarray | None = None) -> np.ndarray:
    """Quantise already display-referred 0-1 values to 8 bits.

    Used for sources whose code values are already gamma/display encoded (e.g. a
    video-range DPX). Applying a tone curve to these would double-encode them and
    wash the image out, so they are only clipped and scaled.

    Args:
        normalised_rgb: ``(H, W)`` or ``(H, W, 3)`` values in 0-1.
        alpha: Optional ``(H, W)`` coverage in 0-1, appended as a 4th channel.

    Returns:
        ``uint8`` array with 1, 3 or 4 channels.
    """
    encoded = np.clip(np.asarray(normalised_rgb, dtype=np.float32), 0.0, 1.0)
    if encoded.ndim == 2:
        encoded = encoded[:, :, np.newaxis]
    if alpha is not None:
        a = np.clip(np.asarray(alpha, dtype=np.float32), 0.0, 1.0)
        if a.ndim == 3:
            a = a[:, :, 0]
        encoded = np.concatenate([encoded, a[:, :, np.newaxis]], axis=2)
    return (encoded * 255.0 + 0.5).clip(0, 255).astype(np.uint8)
