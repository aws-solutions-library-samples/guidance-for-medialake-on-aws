"""From an Elemental Inference centre track to draft crop spans — pure, no AWS.

Elemental Inference's smart crop reports one region-of-interest CENTRE per frame
(``centerPoint {xPosition, yPosition, scale: 10000}``), not a box. This module turns that
track into a crop plan per ratio: spans (shots when the asset has them, otherwise windows of
similar centres) and, per span, the largest box of the ratio centred on the span's median
centre and kept inside the frame.

The median, not the mean: a centre that jumps to a passing object for a few frames moves
a mean but not a median, and a static box per span should sit where the subject spends
most of the span.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from statistics import median
from typing import Any

__all__ = [
    "CentrePoint",
    "DraftSpan",
    "box_for_centre",
    "derive_spans",
    "parse_centre_items",
    "spans_to_items",
]

#: Windows used when the asset has no shot lane, in milliseconds.
DEFAULT_WINDOW_MS = 2000
#: Two adjacent windows merge while their median centres are this close (fraction of width).
MERGE_TOLERANCE = 0.04


@dataclass(frozen=True)
class CentrePoint:
    """One frame's region-of-interest centre, as fractions of the frame (0..1)."""

    t_ms: int
    x: float
    y: float


@dataclass(frozen=True)
class DraftSpan:
    start_ms: int
    end_ms: int
    x: float
    y: float
    #: 1 when every centre in the span agrees, falling as they spread.
    confidence: float


def parse_centre_items(items: list[dict[str, Any]], *, timescale: int = 1000) -> list[CentrePoint]:
    """Centre points from GetMetadata ``items`` (``pts`` in ``timescale`` units)."""
    points: list[CentrePoint] = []
    for item in items:
        crop = ((item.get("metadata") or {}).get("smartCropping") or {}).get("crop") or {}
        centre = crop.get("centerPoint") or {}
        scale = centre.get("scale") or 10000
        try:
            pts = int(item["pts"])
            x = float(centre["xPosition"]) / float(scale)
            y = float(centre["yPosition"]) / float(scale)
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        points.append(
            CentrePoint(
                t_ms=int(Fraction(pts * 1000, timescale)),
                x=min(max(x, 0.0), 1.0),
                y=min(max(y, 0.0), 1.0),
            )
        )
    points.sort(key=lambda p: p.t_ms)
    deduped: list[CentrePoint] = []
    for point in points:
        if deduped and deduped[-1].t_ms == point.t_ms:
            deduped[-1] = point
        else:
            deduped.append(point)
    return deduped


def _span_from(points: list[CentrePoint], start_ms: int, end_ms: int) -> DraftSpan:
    inside = [p for p in points if start_ms <= p.t_ms < end_ms]
    if not inside:
        # No centre fell in the span (a very short shot): use the nearest one.
        nearest = min(points, key=lambda p: abs(p.t_ms - start_ms))
        inside = [nearest]
    xs = [p.x for p in inside]
    ys = [p.y for p in inside]
    mx, my = median(xs), median(ys)
    spread = median(abs(x - mx) for x in xs)
    return DraftSpan(start_ms, end_ms, mx, my, round(max(0.0, 1.0 - 4.0 * spread), 3))


def derive_spans(
    points: list[CentrePoint],
    *,
    start_ms: int,
    end_ms: int,
    cuts_ms: list[int] | None = None,
    window_ms: int = DEFAULT_WINDOW_MS,
    merge_tolerance: float = MERGE_TOLERANCE,
) -> list[DraftSpan]:
    """Contiguous spans over ``[start_ms, end_ms)``, one box centre each.

    With ``cuts_ms`` (shot boundaries), every shot is a span: a crop that holds within a
    shot and changes at a cut reads as edited. Without them, fixed windows are merged while
    their centres stay within ``merge_tolerance`` of the running span, so a static scene
    becomes one span and a pan becomes several.
    """
    if not points:
        raise ValueError("Elemental Inference returned no region-of-interest centres")
    if end_ms <= start_ms:
        raise ValueError("the analysed range is empty")
    if cuts_ms:
        bounds = sorted({start_ms, end_ms, *(c for c in cuts_ms if start_ms < c < end_ms)})
        return [_span_from(points, a, b) for a, b in zip(bounds, bounds[1:], strict=False)]

    windows: list[DraftSpan] = []
    t = start_ms
    while t < end_ms:
        windows.append(_span_from(points, t, min(t + window_ms, end_ms)))
        t += window_ms
    merged: list[DraftSpan] = [windows[0]]
    for w in windows[1:]:
        last = merged[-1]
        if abs(w.x - last.x) <= merge_tolerance and abs(w.y - last.y) <= merge_tolerance:
            merged[-1] = _span_from(points, last.start_ms, w.end_ms)
        else:
            merged.append(w)
    return merged


def _even(n: float) -> int:
    v = int(n)
    return v if v % 2 == 0 else v - 1


def box_for_centre(
    cx: float, cy: float, *, ratio: Fraction, source_width: int, source_height: int
) -> dict[str, int]:
    """The largest even box of ``ratio`` inside the source, centred on (cx, cy) and clamped."""
    if Fraction(source_width, source_height) >= ratio:
        height = _even(source_height)
        width = _even(height * ratio)
    else:
        width = _even(source_width)
        height = _even(width / ratio)
    x = _even(min(max(cx * source_width - width / 2, 0), source_width - width))
    y = _even(min(max(cy * source_height - height / 2, 0), source_height - height))
    return {"x": max(0, x), "y": max(0, y), "width": width, "height": height}


def spans_to_items(
    spans: list[DraftSpan], *, ratio: Fraction, source_width: int, source_height: int
) -> list[dict[str, Any]]:
    """Segment-write items for a ``reframe.crop.*`` lane (ms at rate 1000, so spans tile)."""
    items: list[dict[str, Any]] = []
    for span in spans:
        box = box_for_centre(
            span.x, span.y, ratio=ratio, source_width=source_width, source_height=source_height
        )
        items.append(
            {
                "timeRange": {
                    "start_time": {"value": span.start_ms, "rate": 1000},
                    "duration": {"value": span.end_ms - span.start_ms, "rate": 1000},
                },
                "payload": {
                    "cropX": box["x"],
                    "cropY": box["y"],
                    "cropWidth": box["width"],
                    "cropHeight": box["height"],
                    "sourceWidth": source_width,
                    "sourceHeight": source_height,
                    "cropSource": "inference",
                    "confidence": span.confidence,
                },
            }
        )
    return items
