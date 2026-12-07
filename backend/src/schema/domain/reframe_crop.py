"""Reframe crop lanes: which namespace holds the crop plan for a ratio.

A namespace is exactly one block, so every ratio is its own lane. The seven preset ratios
are seeded system blocks (``catalog.REFRAME_CROP_PRESETS``); a custom ratio gets a tenant
lane of the same shape the first time someone saves or infers a plan for it.

The ratio rules mirror the ``mediaconvert-submit`` node's ``normalize_ratio_key`` so one
shape has one lane: lowest terms (``10:14`` is ``5x7``), and a ratio equal to a preset is
the preset (``18:32`` is ``9x16``). Whole numbers 1-100, between 1:3 and 3:1.
"""

from __future__ import annotations

from fractions import Fraction

from domain.catalog import REFRAME_CROP_PRESETS
from domain.errors import SchemaValidationError

__all__ = [
    "CROP_LANE_PREFIX",
    "crop_lane_namespace",
    "is_preset_ratio_key",
    "normalize_ratio_key",
    "plan_name_slug",
]

CROP_LANE_PREFIX = "reframe.crop."
_MAX_TERM = 100

#: A plan name is free text; its slug is what the namespace carries. Kept well inside the
#: 128-character namespace limit together with the prefix and the longest ratio key.
_MAX_SLUG = 48
_MAX_PLAN_NAME = 80
_MIN_SHAPE = Fraction(1, 3)
_MAX_SHAPE = Fraction(3, 1)


def _preset_fraction(key: str) -> Fraction:
    w, h = key.replace("_", ".").split("x")
    return Fraction(w) / Fraction(h)


_PRESET_BY_FRACTION: dict[Fraction, str] = {_preset_fraction(k): k for k in REFRAME_CROP_PRESETS}


def _invalid(raw: str, why: str) -> SchemaValidationError:
    return SchemaValidationError(f"aspect ratio {raw!r} {why}", field="aspectRatio")


def normalize_ratio_key(raw: str) -> str:
    """The lane key for any spelling of a ratio (``5x7``, ``9x16``, ``1_91x1``)."""
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid(str(raw), "is empty; use W:H such as 5:7")
    text = "".join(raw.split()).lower().replace(":", "x").replace("/", "x")
    if text.replace(".", "_") in REFRAME_CROP_PRESETS:
        return text.replace(".", "_")
    parts = text.split("x")
    if len(parts) != 2:
        raise _invalid(raw, "is not W:H (for example 5:7)")
    try:
        frac = Fraction(parts[0].replace("_", ".")) / Fraction(parts[1].replace("_", "."))
    except (ValueError, ZeroDivisionError):
        raise _invalid(raw, "needs two positive numbers, such as 5:7") from None
    if frac <= 0:
        raise _invalid(raw, "needs two positive numbers, such as 5:7")
    if frac in _PRESET_BY_FRACTION:
        return _PRESET_BY_FRACTION[frac]
    if not all(p.isdigit() for p in parts):
        raise _invalid(raw, "must use whole numbers for a custom ratio")
    w, h = int(parts[0]), int(parts[1])
    if not (1 <= w <= _MAX_TERM and 1 <= h <= _MAX_TERM):
        raise _invalid(raw, f"must use whole numbers from 1 to {_MAX_TERM}")
    if not (_MIN_SHAPE <= frac <= _MAX_SHAPE):
        raise _invalid(raw, "must be between 1:3 and 3:1")
    return f"{frac.numerator}x{frac.denominator}"


def is_preset_ratio_key(key: str) -> bool:
    return key in REFRAME_CROP_PRESETS


def plan_name_slug(name: str | None) -> str:
    """The namespace segment for a plan name: lowercase letters, digits and ``-``.

    ``"TikTok Hero"`` → ``tiktok-hero``. An empty name (or only punctuation) is the
    ratio's default plan and has no segment. Raises when the name is too long, or when it
    has no letter or digit but is not empty, so two different names cannot collapse into
    the default plan by accident.
    """
    if name is None:
        return ""
    text = name.strip()
    if not text:
        return ""
    if len(text) > _MAX_PLAN_NAME:
        raise SchemaValidationError(
            f"plan name is longer than {_MAX_PLAN_NAME} characters", field="planName"
        )
    out: list[str] = []
    for ch in text.lower():
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    slug = "".join(out).strip("-")[:_MAX_SLUG].strip("-")
    if not slug:
        raise SchemaValidationError(
            "plan name needs at least one letter or digit (a-z, 0-9)", field="planName"
        )
    return slug


def crop_lane_namespace(raw: str, plan_name: str | None = None) -> str:
    """``reframe.crop.<key>`` for a ratio's default plan, ``reframe.crop.<key>.<slug>`` for a
    named one (``reframe.crop.9x16.tiktok``)."""
    slug = plan_name_slug(plan_name)
    base = f"{CROP_LANE_PREFIX}{normalize_ratio_key(raw)}"
    return f"{base}.{slug}" if slug else base
