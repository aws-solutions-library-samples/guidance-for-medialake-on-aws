"""Write rules for reframe crop lanes (``reframe.crop.<ratio>``).

A crop plan is a render instruction, so a lane that saves must also render. The schema
checks types; these rules check what the schema cannot: that each box has the lane's
shape and lies inside the source it was drawn on, and that a whole-lane write tiles
time with no gap or overlap (each span holds its box until the next one starts).

The same rules run again in ``mediaconvert-submit`` before a job is built; checking at
save time means a reviewer approves something that will render, rather than finding out
at render time.

Failures use the segment plane's ``{field, rule, message}`` shape so the route returns
them with every other validation failure (422, nothing written).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

__all__ = ["CROP_LANE_PREFIX", "is_crop_lane", "validate_crop_lane"]

CROP_LANE_PREFIX = "reframe.crop."

#: Each box may miss the exact ratio by even-rounding: within this many pixels of the
#: short side, the same tolerance the render node applies.
_SHAPE_TOLERANCE_PX = 4


def is_crop_lane(namespace: str) -> bool:
    return namespace.startswith(CROP_LANE_PREFIX)


def _lane_ratio(namespace: str) -> Fraction | None:
    # ``reframe.crop.<ratio>`` or a named plan ``reframe.crop.<ratio>.<slug>``: the ratio
    # is the first segment after the prefix (preset keys spell a decimal point as ``_``).
    key = namespace[len(CROP_LANE_PREFIX) :].split(".", 1)[0]
    try:
        w, h = key.replace("_", ".").split("x")
        ratio = Fraction(w) / Fraction(h)
    except (ValueError, ZeroDivisionError):
        return None
    return ratio if ratio > 0 else None


def _rational(time: Any) -> Fraction | None:
    """An OTIO ``{value, rate}`` as exact seconds."""
    if not isinstance(time, dict):
        return None
    try:
        value = Fraction(str(time.get("value")))
        rate = Fraction(str(time.get("rate")))
    except (ValueError, ZeroDivisionError, TypeError):
        return None
    return value / rate if rate > 0 else None


def _span(item: dict) -> tuple[Fraction, Fraction] | None:
    time_range = item.get("timeRange") or item.get("time_range")
    if not isinstance(time_range, dict):
        return None
    start = _rational(time_range.get("start_time") or time_range.get("startTime"))
    duration = _rational(time_range.get("duration"))
    if start is None or duration is None or duration <= 0:
        return None
    return start, start + duration


def _failure(where: str, rule: str, message: str) -> dict[str, str]:
    return {"field": where, "rule": rule, "message": message}


def _int(payload: dict, key: str) -> int | None:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if float(value).is_integer() else None


def _box_failures(namespace: str, where: str, payload: dict) -> list[dict[str, str]]:
    x, y = _int(payload, "cropX"), _int(payload, "cropY")
    w, h = _int(payload, "cropWidth"), _int(payload, "cropHeight")
    sw, sh = _int(payload, "sourceWidth"), _int(payload, "sourceHeight")
    if None in (x, y, w, h, sw, sh):
        return [
            _failure(
                where,
                "crop_box_required",
                "a crop span needs whole-number cropX, cropY, cropWidth, cropHeight, "
                "sourceWidth and sourceHeight",
            )
        ]
    failures: list[dict[str, str]] = []
    if x < 0 or y < 0 or w < 2 or h < 2 or sw < 2 or sh < 2:
        failures.append(
            _failure(where, "crop_box_positive", "crop offsets are >= 0 and sizes are >= 2 px")
        )
    elif x + w > sw or y + h > sh:
        failures.append(
            _failure(
                where,
                "crop_box_in_source",
                f"the box ({x},{y}) {w}x{h} lies outside the {sw}x{sh} source",
            )
        )
    ratio = _lane_ratio(namespace)
    off_shape = (
        ratio is not None
        and w >= 2
        and h >= 2
        and abs(Fraction(w, h) - ratio) > Fraction(_SHAPE_TOLERANCE_PX, min(w, h))
    )
    if off_shape:
        key = namespace[len(CROP_LANE_PREFIX) :].split(".", 1)[0]
        failures.append(
            _failure(
                where,
                "crop_box_shape",
                f"a {w}x{h} box does not have the {key.replace('_', '.')} shape of this lane",
            )
        )
    return failures


def validate_crop_lane(
    namespace: str,
    items: list[dict],
    *,
    whole_lane: bool,
) -> list[dict[str, str]]:
    """Every rule failure for a crop-lane write; empty when the write may proceed.

    ``whole_lane`` is true when ``items`` is the complete new version (a one-call write
    or an edit, which copies the whole lane). Only then is the timing checked: an
    assembly written over several calls is checked per item, and the render node checks
    the committed lane again.
    """
    if not is_crop_lane(namespace):
        return []
    failures: list[dict[str, str]] = []
    spans: list[tuple[Fraction, Fraction, str]] = []
    sizes: set[tuple[int, int]] = set()
    for index, item in enumerate(items):
        where = str(item.get("id") or f"[{index}]")
        payload = item.get("payload") or {}
        failures.extend(_box_failures(namespace, where, payload))
        sw, sh = _int(payload, "sourceWidth"), _int(payload, "sourceHeight")
        if sw is not None and sh is not None:
            sizes.add((sw, sh))
        span = _span(item)
        if span is None:
            failures.append(
                _failure(where, "crop_span_time", "a crop span needs a positive time range")
            )
        else:
            spans.append((span[0], span[1], where))
    if len(sizes) > 1:
        failures.append(
            _failure(
                namespace,
                "crop_source_size",
                "every span of a crop plan is drawn on the same source size; got "
                + ", ".join(f"{w}x{h}" for w, h in sorted(sizes)),
            )
        )
    if whole_lane and len(spans) > 1:
        spans.sort()
        for (_, prev_end, prev), (start, _end, cur) in zip(spans, spans[1:], strict=False):
            if start < prev_end:
                failures.append(
                    _failure(cur, "crop_span_overlap", f"span {cur} starts inside span {prev}")
                )
            elif start > prev_end:
                failures.append(
                    _failure(
                        cur,
                        "crop_span_gap",
                        f"span {cur} starts {float(start - prev_end):.3f} s after span {prev} "
                        "ends; crop spans must be contiguous",
                    )
                )
    return failures
