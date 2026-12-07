"""Interval arithmetic for m2cv6's ``embedding.exclude_overlap``.

This module answers one question: given an utterance and the timeline of regions where
two people were speaking at once, which parts of that utterance are safe to build a
voiceprint from?

WHY IT IS ITS OWN MODULE, AND PURE

It is arithmetic over numbers, so it is testable exhaustively without audio, without a
model and without AWS — and it needs to be, because getting it wrong is invisible in the
output. A voiceprint built over another speaker's words is still 256 finite numbers; it
simply sits somewhere between two people in cosine space, and the clustering then either
merges two speakers or splits one. Measured against the real graph, excluding a
one-second interjection from a five-second sentence moves the voiceprint from 0.0876 to
0.0075 cosine distance from a clean reference of the same voice — an order of magnitude.
So this is not hygiene.

WHAT IT DOES NOT DO

It does not decide whether a residue is long enough to embed. That floor is m2cv6's
``min_embedding_duration_sec`` (0.75 s), it is applied to the RETAINED total rather than
the wall-clock span, and it lives with the request builder so the reason a region was
skipped travels with the region.

"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

__all__ = ["merge_intervals", "subtract_intervals", "total_duration"]

#: Interval endpoints closer than this are the same instant. Frame boundaries arrive as
#: multiples of 270/16000 = 0.016875 s and round-trip through JSON, so an exact equality
#: test would occasionally leave a zero-width sliver that reads as a real span.
EPSILON = 1e-9


def merge_intervals(
    intervals: Iterable[Sequence[float]],
) -> list[tuple[float, float]]:
    """Sort and coalesce touching or overlapping intervals.

    Done before subtracting, because the overlap timeline is a union rather than a
    partition: two overlap regions that abut would otherwise each be subtracted
    separately and leave a zero-width fragment between them.
    """
    cleaned: list[tuple[float, float]] = []
    for interval in intervals:
        start, end = float(interval[0]), float(interval[1])
        if end - start > EPSILON:
            cleaned.append((start, end))
    if not cleaned:
        return []

    cleaned.sort()
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + EPSILON:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def subtract_intervals(
    start: float,
    end: float,
    remove: Iterable[Sequence[float]],
) -> list[tuple[float, float]]:
    """``[start, end)`` minus every interval in ``remove``.

    Returns the surviving spans in order, each strictly wider than :data:`EPSILON`. An
    utterance entirely inside an overlap yields an EMPTY list — which is the honest
    answer, and the caller's job to label rather than to paper over: the utterance still
    carries transcript text, so it must not be dropped, but there is no clean audio to
    characterise its speaker from either.

    ``remove`` need not be sorted or disjoint; it is merged first.
    """
    if end - start <= EPSILON:
        return []

    spans: list[tuple[float, float]] = []
    cursor = start
    for gap_start, gap_end in merge_intervals(remove):
        if gap_end <= cursor + EPSILON:
            continue  # entirely before what is left
        if gap_start >= end - EPSILON:
            break  # and the rest are too, since they are sorted
        if gap_start > cursor + EPSILON:
            spans.append((cursor, min(gap_start, end)))
        cursor = max(cursor, gap_end)
        if cursor >= end - EPSILON:
            return spans
    if end - cursor > EPSILON:
        spans.append((cursor, end))
    return spans


def total_duration(spans: Iterable[Sequence[float]]) -> float:
    """Summed length of ``spans``.

    The quantity the embedding floor is applied to. Deliberately the sum of the retained
    parts and not ``end - start``: a four-second sentence of which three and a half
    seconds is overlapped has half a second of usable voice, and treating it as four is
    how a voiceprint of two people gets built and believed.
    """
    return sum(max(0.0, float(s[1]) - float(s[0])) for s in spans)
