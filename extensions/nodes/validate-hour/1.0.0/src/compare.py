"""Compare a live hour's incremental segments with a whole-hour reference (pure).

The measures are the shadow phase's exit criteria:
interview count within ``count_tolerance``, every matched interview's IoU at least
``min_iou``, and every matched start within ``start_tolerance_ms``. Interviews are matched
one to one, largest IoU first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

INTERVIEW = "interview"
_HMS = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")


def parse_ms(value: Any) -> int | None:
    """``hh:mm:ss(.sss)`` or a number of seconds as ms; ``None`` when it does not parse."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    m = _HMS.match(text)
    if m:
        seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        return round(seconds * 1000)
    try:
        number = float(text)
    except ValueError:
        return None
    return round(number * 1000) if number == number else None


@dataclass(frozen=True)
class Span:
    """One interview: its bounds in ms and its participants' speaker ids."""

    key: str
    start_ms: int
    end_ms: int
    speakers: frozenset[str]


def _speakers(participants: Any) -> frozenset[str]:
    return frozenset(
        str(p.get("speaker_id"))
        for p in participants or []
        if isinstance(p, dict) and p.get("speaker_id")
    )


def state_interviews(hour: dict[str, Any]) -> list[Span]:
    """The hour state's interview segments (``seq`` is the key)."""
    out = []
    for segment in hour.get("segments") or []:
        if not isinstance(segment, dict) or segment.get("kind") != INTERVIEW:
            continue
        start, end = segment.get("start_ms"), segment.get("end_ms")
        if start is None or end is None or int(end) <= int(start):
            continue
        out.append(
            Span(
                f"seq:{segment.get('seq')}",
                int(start),
                int(end),
                _speakers(segment.get("participants")),
            )
        )
    return sorted(out, key=lambda s: s.start_ms)


def partition_interviews(segments: Any) -> list[Span]:
    """A partition answer's interview segments (position is the key)."""
    out = []
    for index, segment in enumerate(segments if isinstance(segments, list) else []):
        if not isinstance(segment, dict) or segment.get("kind") != INTERVIEW:
            continue
        start, end = parse_ms(segment.get("start_time")), parse_ms(segment.get("end_time"))
        if start is None or end is None or end <= start:
            continue
        out.append(Span(f"ref:{index}", start, end, _speakers(segment.get("participants"))))
    return sorted(out, key=lambda s: s.start_ms)


def _rational_ms(value: Any) -> int | None:
    if isinstance(value, dict):
        try:
            return round(float(value.get("value")) / float(value.get("rate") or 1.0) * 1000)
        except (TypeError, ValueError):
            return None
    return None


def lane_interviews(rows: Any) -> list[Span]:
    """Interview lane rows (``editorial.interviews``) as spans.

    an ``ad_break`` row is not an interview, and the part rows of one
    interview (the same ``interviewEntityId``) are one span from its first part's start to
    its last part's end.
    """
    out = []
    by_entity: dict[str, int] = {}
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            continue
        payload_ = row.get("payload") if isinstance(row.get("payload"), dict) else row
        if payload_.get("kind") == "ad_break" or row.get("kind") == "ad_break":
            continue
        time_range = row.get("timeRange") or {}
        start = _rational_ms(time_range.get("start_time"))
        duration = _rational_ms(time_range.get("duration"))
        if start is None or duration is None or duration <= 0:
            continue
        payload = row.get("payload") or {}
        entity = payload_.get("interviewEntityId") if payload_.get("part") else None
        span = Span(
            f"lane:{index}", start, start + duration, _speakers(payload.get("participants"))
        )
        if entity and entity in by_entity:
            prev = out[by_entity[entity]]
            out[by_entity[entity]] = Span(
                prev.key,
                min(prev.start_ms, span.start_ms),
                max(prev.end_ms, span.end_ms),
                prev.speakers | span.speakers,
            )
            continue
        if entity:
            by_entity[entity] = len(out)
        out.append(span)
    return sorted(out, key=lambda s: s.start_ms)


def _same_interview(a: Span, b: Span) -> bool:
    """The same interviewer and guest: at least two speakers in common."""
    return len(a.speakers & b.speakers) >= 2


def fuse(spans: list[Span], gap_ms: int, break_ms: int = 0) -> list[Span]:
    """Back-to-back interviews (at most ``gap_ms`` apart) as one; ``gap_ms`` 0 keeps them.

    ``break_ms``: two consecutive interviews at most that far apart, with at
    least two speakers in common, are one interview across the break between them (an ad
    break or promo block, which the whole-hour reference partitions as some other kind and
    the live hour joins). A different guest is a different interview however close.

    Whether a model splits one conversation into two consecutive interview segments, with
    nothing between them, is the least stable judgement of a partition: identical
    whole-hour calls split the same stretch into one, two or three. Fusing both sides
    compares where interviews are, not where a model drew a line inside one.
    """
    if gap_ms <= 0 and break_ms <= 0:
        return sorted(spans, key=lambda s: s.start_ms)
    out: list[Span] = []
    for span in sorted(spans, key=lambda s: s.start_ms):
        gap = span.start_ms - out[-1].end_ms if out else None
        if out and (
            (gap_ms > 0 and gap <= gap_ms)
            or (break_ms > 0 and gap <= break_ms and _same_interview(out[-1], span))
        ):
            prev = out[-1]
            out[-1] = Span(
                f"{prev.key}+{span.key}",
                prev.start_ms,
                max(prev.end_ms, span.end_ms),
                prev.speakers | span.speakers,
            )
        else:
            out.append(span)
    return out


def state_breaks(hour: dict[str, Any]) -> list[tuple[int, int]]:
    """The live hour's ad breaks: its ``ad_break`` segments and the breaks
    recorded on the interviews they were joined into."""
    out: list[tuple[int, int]] = []
    for segment in hour.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        if segment.get("kind") == "ad_break" and segment.get("end_ms") is not None:
            out.append((int(segment["start_ms"]), int(segment["end_ms"])))
        for b in segment.get("breaks") or []:
            if (
                isinstance(b, dict)
                and b.get("start_ms") is not None
                and b.get("end_ms") is not None
            ):
                out.append((int(b["start_ms"]), int(b["end_ms"])))
    return sorted(out)


def align_to_d14(
    reference: list[Span],
    incremental: list[Span],
    break_ms: int,
    breaks: list[tuple[int, int]] | None = None,
) -> list[Span]:
    """Score the whole-hour reference on granularity.

    The reference prompt does not follow it may merge two guests interviewed back to
    back into one interview, and split one interview at an ad break. Its speaker ids are the
    transcript's window labels, so who is speaking cannot be compared across the two sides;
    the live hour's own interviews say where puts the lines, and the reference is aligned
    to them only where they follow the rule:

    - two consecutive reference interviews at most ``break_ms`` apart that one live interview
      spans (it starts before the first ends and ends after the second starts), with one of
      the live hour's ad ``breaks`` between them, are one;
    - a reference interview that holds two or more live interviews (each at least 80 % inside
      it) whose speakers differ, a guest or an interviewer change, is cut between them, at the
      middle of the gap.

    Everything else of the reference is kept, so a live boundary that follows no rule still
    fails the comparison. ``break_ms`` 0 returns the reference as it is.
    """
    if break_ms <= 0 or not reference:
        return list(reference)
    ref = sorted(reference, key=lambda s: s.start_ms)
    fused: list[Span] = [ref[0]]
    for span in ref[1:]:
        prev = fused[-1]
        spans_both = any(i.start_ms < prev.end_ms and i.end_ms > span.start_ms for i in incremental)
        a_break = any(
            lo < span.start_ms + 5000 and hi > prev.end_ms - 5000 for lo, hi in breaks or []
        )
        if span.start_ms - prev.end_ms <= break_ms and spans_both and a_break:
            fused[-1] = Span(
                f"{prev.key}+{span.key}",
                prev.start_ms,
                max(prev.end_ms, span.end_ms),
                prev.speakers | span.speakers,
            )
        else:
            fused.append(span)
    out: list[Span] = []
    for r in fused:
        inside = sorted(
            (
                i
                for i in incremental
                if i.end_ms > i.start_ms
                and min(i.end_ms, r.end_ms) - max(i.start_ms, r.start_ms)
                >= 0.8 * (i.end_ms - i.start_ms)
            ),
            key=lambda i: i.start_ms,
        )
        cuts = [
            (a.end_ms + b.start_ms) // 2
            for a, b in zip(inside, inside[1:], strict=False)
            if a.speakers and b.speakers and a.speakers != b.speakers
        ]
        bounds = [r.start_ms, *[c for c in cuts if r.start_ms < c < r.end_ms], r.end_ms]
        for n, (lo, hi) in enumerate(zip(bounds, bounds[1:], strict=False)):
            out.append(Span(r.key if len(bounds) == 2 else f"{r.key}/{n + 1}", lo, hi, r.speakers))
    return out


def agreement(a: list[Span], b: list[Span]) -> float:
    """Sum of the one-to-one matched IoUs over the larger count (1.0 is identical)."""
    n = max(len(a), len(b))
    if n == 0:
        return 1.0
    return sum(m["iou"] for m in compare(a, b)["matched"]) / n


def medoid(samples: list[list[Span]]) -> tuple[int, list[float]]:
    """The sample that agrees most with the others (the first wins a tie), and each score."""
    scores = [
        sum(agreement(a, b) for j, b in enumerate(samples) if j != i) for i, a in enumerate(samples)
    ]
    best = max(range(len(samples)), key=lambda i: (scores[i], -i))
    return best, [round(score, 4) for score in scores]


def iou(a: Span, b: Span) -> float:
    inter = max(0, min(a.end_ms, b.end_ms) - max(a.start_ms, b.start_ms))
    union = max(a.end_ms, b.end_ms) - min(a.start_ms, b.start_ms)
    return inter / union if union > 0 else 0.0


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float | None:
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


def compare(
    incremental: list[Span],
    reference: list[Span],
    *,
    count_tolerance: int = 1,
    min_iou: float = 0.9,
    start_tolerance_ms: int = 30_000,
) -> dict[str, Any]:
    """The diff report: counts, matches, the tolerances' verdict."""
    pairs = sorted(
        (
            (iou(a, b), i, j)
            for i, a in enumerate(incremental)
            for j, b in enumerate(reference)
            if iou(a, b) > 0
        ),
        reverse=True,
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    matched: list[dict[str, Any]] = []
    for score, i, j in pairs:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        a, b = incremental[i], reference[j]
        participants = _jaccard(a.speakers, b.speakers)
        matched.append(
            {
                "incremental": a.key,
                "reference": b.key,
                "iou": round(score, 4),
                "start_offset_ms": a.start_ms - b.start_ms,
                "end_offset_ms": a.end_ms - b.end_ms,
                "participants_jaccard": None if participants is None else round(participants, 4),
                "incremental_ms": [a.start_ms, a.end_ms],
                "reference_ms": [b.start_ms, b.end_ms],
            }
        )
    matched.sort(key=lambda m: m["reference_ms"][0])
    ious = [m["iou"] for m in matched]
    offsets = [abs(m["start_offset_ms"]) for m in matched]
    count_delta = len(incremental) - len(reference)
    checks = {
        "count": abs(count_delta) <= count_tolerance,
        "iou": all(score >= min_iou for score in ious),
        "starts": all(offset <= start_tolerance_ms for offset in offsets),
    }
    return {
        "incremental_interviews": len(incremental),
        "reference_interviews": len(reference),
        "count_delta": count_delta,
        "matched_count": len(matched),
        "matched": matched,
        "unmatched_incremental": [
            {"key": a.key, "ms": [a.start_ms, a.end_ms]}
            for i, a in enumerate(incremental)
            if i not in used_a
        ],
        "unmatched_reference": [
            {"key": b.key, "ms": [b.start_ms, b.end_ms]}
            for j, b in enumerate(reference)
            if j not in used_b
        ],
        "mean_iou": round(sum(ious) / len(ious), 4) if ious else None,
        "min_iou": min(ious) if ious else None,
        "max_start_offset_ms": max(offsets) if offsets else None,
        "tolerances": {
            "count": count_tolerance,
            "min_iou": min_iou,
            "start_ms": start_tolerance_ms,
        },
        "checks": checks,
        "within_tolerance": all(checks.values()),
    }
