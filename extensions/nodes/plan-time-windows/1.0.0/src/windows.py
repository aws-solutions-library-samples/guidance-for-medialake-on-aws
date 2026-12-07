"""Plan a long timeline into bounded windows.

Pure functions over plain lists — no AWS, no I/O — so the arithmetic is testable without an
asset. The node handler is a thin wrapper.

## Why this is its own node rather than logic inside a consumer

Every stage that processes a whole asset in one invocation has the same ceiling: a Lambda
wall. Measured on this deployment's ASR, the real-time factor is 1.121, so a 900-second wall
fits ~803 seconds of audio — and assets are routinely longer. The fix is always the same
shape (split the timeline, process each part, merge), and the SPLIT is the part with no
stage-specific logic in it. Media2Cloud V6 agrees: it has two chunkers
(``StateFixedChunkingForVAD`` at 720 s and ``StateDynamicChunkingBySpeechTurns`` at 360 s)
that differ only in how they choose boundaries.

So this plans windows for anything with a timeline — audio, video, a transcript, a telemetry
series — and returns a plain list the ``map-items`` node can fan out over.

## Two modes, because there are two honest ways to cut a timeline

``fixed``
    Divide ``[0, duration]`` into equal windows. Boundaries are arithmetic, so a window
    boundary can land in the middle of anything. Correct when the consumer is
    position-independent (a VAD reading raw audio) and wrong when it is not.

``regions``
    Group an existing list of regions so each group's EXTENT stays within the budget, and
    NEVER split a region. Correct when the consumer must not see a partial unit — a decoder
    handed half an utterance produces a fluent wrong answer rather than an error, which is
    the failure this mode exists to prevent.

**A region longer than the budget becomes its own oversized window** rather than being
split, because there is no boundary inside it that ``regions`` mode is allowed to invent.
That is the safe default and it is also a real dead end: an asset of CONTINUOUS content —
a 30-minute monologue with no pause the segmenter can see — is one region, and no amount of
grouping bounds it.

``split_oversized`` is the escape hatch for exactly that case. It cuts an oversized region at
the budget, which lands mid-content, and it is OFF by default because that cut is the very
thing this mode exists to avoid. Turning it on is a choice between a seam and a failure, and
the caller is the only one who can make it — so the plan REPORTS which windows came from a
split (``split_from_region``) rather than hiding it, and ``overlap_sec`` is available to give
the consumer context either side of the seam.

"""

from __future__ import annotations

import math
from typing import Any, Final

__all__ = [
    "MODES",
    "MODE_FIXED",
    "MODE_REGIONS",
    "WindowPlanError",
    "normalize_regions",
    "plan_fixed",
    "plan_regions",
]

#: Equal arithmetic windows over a duration.
MODE_FIXED: Final = "fixed"
#: Groups of whole regions, bounded by extent.
MODE_REGIONS: Final = "regions"

MODES: Final = (MODE_FIXED, MODE_REGIONS)


class WindowPlanError(ValueError):
    """The timeline or the budget cannot produce a window plan."""


def normalize_regions(raw: Any) -> list[dict[str, float]]:
    """``[{start, end}, …]`` in time order, merged where they overlap.

    Overlaps are COALESCED rather than assumed absent. A window's extent is measured from
    its first start to its last end, so two overlapping regions would otherwise be counted
    twice toward the budget and the plan would under-fill every window.

    Accepts ``start``/``end`` in seconds or ``startMs``/``endMs`` in milliseconds, because
    both spellings are already in use across this repo's nodes and a planner that accepts
    only one makes the caller convert for no reason.
    """
    if not isinstance(raw, list):
        raise WindowPlanError(f"regions must be a list, got {type(raw).__name__}")

    parsed: list[tuple[float, float]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise WindowPlanError(f"regions[{index}] is not an object")
        if "start" in item or "end" in item:
            start, end = item.get("start"), item.get("end")
            scale = 1.0
        elif "startMs" in item or "endMs" in item:
            start, end = item.get("startMs"), item.get("endMs")
            scale = 1000.0
        else:
            raise WindowPlanError(
                f"regions[{index}] has neither start/end nor startMs/endMs: {sorted(item)}"
            )
        try:
            begin = float(start) / scale
            finish = float(end) / scale
        except (TypeError, ValueError) as exc:
            raise WindowPlanError(f"regions[{index}] has non-numeric bounds: {exc}") from exc
        if finish <= begin:
            # Zero-length or inverted. Dropped rather than refused: a segmenter's last
            # region can round to zero length, and failing a whole asset over it would be
            # disproportionate.
            continue
        parsed.append((max(0.0, begin), finish))

    parsed.sort()
    merged: list[dict[str, float]] = []
    for begin, finish in parsed:
        if merged and begin <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], finish)
            continue
        merged.append({"start": begin, "end": finish})
    return merged


def plan_fixed(
    duration_sec: float, *, window_sec: float, overlap_sec: float = 0.0
) -> list[dict[str, Any]]:
    """Equal windows over ``[0, duration_sec]``.

    ``overlap_sec`` extends each window's END past its nominal boundary, so consecutive
    windows share that much timeline. Default 0, matching m2cv6's exact-boundary fixed
    chunking. Overlap is for a consumer whose output near an edge is unreliable (a
    detector with a receptive field); it makes the consumer's job easier and the MERGE
    harder, which is why it is off unless asked for.

    The last window is CLAMPED to the duration rather than padded, so no window describes
    time the asset does not have.
    """
    if duration_sec <= 0:
        raise WindowPlanError(f"duration must be positive, got {duration_sec}")
    if window_sec <= 0:
        raise WindowPlanError(f"windowSeconds must be positive, got {window_sec}")
    if overlap_sec < 0:
        raise WindowPlanError(f"overlapSeconds must be >= 0, got {overlap_sec}")
    if overlap_sec >= window_sec:
        raise WindowPlanError(
            f"overlapSeconds {overlap_sec} must be below windowSeconds {window_sec} — an "
            "overlap at or beyond the window means consecutive windows never advance"
        )

    count = max(1, math.ceil(duration_sec / window_sec))
    windows: list[dict[str, Any]] = []
    for index in range(count):
        start = index * window_sec
        end = min(duration_sec, start + window_sec + overlap_sec)
        if end <= start:
            break
        windows.append(
            {
                "index": index,
                "start": round(start, 6),
                "end": round(end, 6),
                "extent_sec": round(end - start, 6),
            }
        )
    return windows


def _split_region(
    region: dict[str, float], *, window_sec: float, overlap_sec: float
) -> list[dict[str, float]]:
    """Cut one oversized region into budget-sized pieces.

    Called only with ``split_oversized`` on. Every piece is marked so the caller can see the
    seam it accepted; the pieces cover the region with no gap, and ``overlap_sec`` extends
    each piece's end so a consumer sees context past the cut.
    """
    pieces: list[dict[str, float]] = []
    start = region["start"]
    while start < region["end"]:
        end = min(region["end"], start + window_sec)
        pieces.append(
            {
                "start": start,
                "end": min(region["end"], end + overlap_sec),
                "split_from_region": True,
            }
        )
        start = end
    return pieces


def plan_regions(
    regions: list[dict[str, float]],
    *,
    window_sec: float,
    split_oversized: bool = False,
    overlap_sec: float = 0.0,
) -> list[dict[str, Any]]:
    """Group whole regions so each group's EXTENT stays within ``window_sec``.

    Extent, not summed region duration: what a consumer pays for is usually the span it has
    to load and traverse, including the gaps inside it. Budgeting on summed duration would
    let a group of brief regions spread over an hour pass a 360-second budget.

    Each window carries its own ``regions``, so a consumer receives whole units and never
    has to re-derive which ones fall inside a span.
    """
    if window_sec <= 0:
        raise WindowPlanError(f"windowSeconds must be positive, got {window_sec}")
    if overlap_sec < 0:
        raise WindowPlanError(f"overlapSeconds must be >= 0, got {overlap_sec}")
    if not regions:
        return []

    if split_oversized:
        expanded: list[dict[str, float]] = []
        for region in regions:
            if (region["end"] - region["start"]) > window_sec:
                expanded.extend(
                    _split_region(region, window_sec=window_sec, overlap_sec=overlap_sec)
                )
            else:
                expanded.append(region)
        regions = expanded

    windows: list[list[dict[str, float]]] = []
    current: list[dict[str, float]] = [regions[0]]

    for region in regions[1:]:
        extent = max(region["end"], current[-1]["end"]) - current[0]["start"]
        if extent > window_sec:
            windows.append(current)
            current = [region]
            continue
        current.append(region)
    windows.append(current)

    planned: list[dict[str, Any]] = []
    for index, group in enumerate(windows):
        start = group[0]["start"]
        end = max(region["end"] for region in group)
        planned.append(
            {
                "index": index,
                "start": round(start, 6),
                "end": round(end, 6),
                "extent_sec": round(end - start, 6),
                # The speech (or whatever the regions denote) actually inside the window,
                # which is the number that predicts a decoder's cost — the extent includes
                # silence it will skip.
                "content_sec": round(sum(r["end"] - r["start"] for r in group), 6),
                "regions": [
                    {"start": round(r["start"], 6), "end": round(r["end"], 6)} for r in group
                ],
                # True when any part of this window came from cutting a region at the
                # budget. Published so a seam is never silent — a consumer or a reviewer
                # can see exactly which windows have a mid-content boundary.
                "has_split_seam": any(r.get("split_from_region") for r in group),
            }
        )
    return planned
