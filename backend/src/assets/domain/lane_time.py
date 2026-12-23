"""Time geometry of a segment lane: chunks, hours, days, and the one rounding rule.

A lane (one segment namespace on one asset) is a timeline of rows split into fixed
**chunks** of ``chunk_ms``; chunk ``c`` covers ``[c · chunk_ms, (c + 1) · chunk_ms)`` and a
row belongs to the chunk containing its start. On an asset with a media timeline the
times are **absolute**: epoch milliseconds on the source's clock, so the same row has
the same chunk on every asset that shares the timeline and a window
``[k·W, (k+1)·W)`` on the ns grid lands on whole chunks. A file-backed asset keeps lane
time from 0.

The API speaks seconds relative to the asset's timeline start; this module owns the
single conversion rule — **half-up rounding from nanoseconds to milliseconds**, applied
to the start and to row times alike — so a window starts exactly on its chunk edge
whatever the start's sub-millisecond part, and relative times are recomputed on the way
out while stored rows never move (the start may move earlier; today an earlier start
shifts every stored row).

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass

NS_PER_MS = 1_000_000
MS_PER_HOUR = 3_600_000
MS_PER_DAY = 86_400_000

#: ``auto`` on a media-timeline asset (a live source or its derived asset), whatever the
#: source's windowSeconds: a 10 s window adds rows to its chunk, a 600 s window covers ten.
LIVE_CHUNK_MS = 60_000
#: ``auto`` on a file-backed asset: the larger of this and duration ÷ FILE_CHUNK_TARGET.
FILE_CHUNK_MIN_MS = 300_000
FILE_CHUNK_TARGET = 40
#: The most one stored item of a chunk holds. A chunk whose rows pass it continues in
#: ``C#{c}#P{i}`` items (any lane, ``whole`` included); only a single row over it is refused.
CHUNK_BYTES_LIMIT = 350 * 1024
#: The most stored items one chunk takes (its base and continuation parts). A replace puts
#: the chunk and its history image in one transaction, so 2 x 4 items of at most
#: ``CHUNK_BYTES_LIMIT`` (2.8 MB) stay under DynamoDB's 4 MB and 100-item transaction limits
#: with room for the control items. About 1.4 MB of rows per chunk.
CHUNK_ITEMS_LIMIT = 4
#: The bytes one TransactWriteItems may carry, by the JSON measure the lane repository uses:
#: under DynamoDB's 4 MB because the marshalled form and per-item overhead are larger. The
#: repository reads these limits from this module at call time, so a test lowers them in
#: one place.
TRANSACTION_BYTES = 3_500_000
#: Lanes with more chunks than this are range-only (reads and writes must carry a range).
RANGE_ONLY_CHUNKS = 2_000
#: The ``chunking: whole`` sentinel: one chunk spanning the asset.
WHOLE = "whole"
AUTO = "auto"


class LaneTimeError(ValueError):
    """A time or chunk setting the lane cannot accept (400/422)."""


def ns_to_ms(ns: int | str) -> int:
    """Nanoseconds → milliseconds, half-up. THE rounding rule; nothing else rounds."""
    value = int(ns)
    return (value + NS_PER_MS // 2) // NS_PER_MS


def ms_to_ns(ms: int) -> int:
    return int(ms) * NS_PER_MS


def seconds_to_ms(seconds: float) -> int:
    """API seconds → ms, half-up through ns so the rule is the same one."""
    return ns_to_ms(round(float(seconds) * 1_000_000_000))


def ms_to_seconds(ms: int) -> float:
    return round(int(ms) / 1000.0, 6)


def absolute_ms(relative_seconds: float, origin_ns: int | str | None) -> int:
    """A row time the API sent (seconds from the timeline start) as absolute ms.

    ``origin_ns`` is the asset's ``mediaTimeline.start`` (ns string); ``None`` for a
    file-backed asset, whose lane time starts at 0.
    """
    origin_ms = 0 if origin_ns is None else ns_to_ms(origin_ns)
    return origin_ms + seconds_to_ms(relative_seconds)


def relative_seconds(absolute: int, origin_ns: int | str | None) -> float:
    """The inverse of :func:`absolute_ms`, computed on the way out."""
    origin_ms = 0 if origin_ns is None else ns_to_ms(origin_ns)
    return ms_to_seconds(int(absolute) - origin_ms)


def chunk_index(ms: int, chunk_ms: int) -> int:
    if chunk_ms <= 0:
        raise LaneTimeError("chunk_ms must be positive")
    return int(ms) // chunk_ms


def chunk_start_ms(chunk: int, chunk_ms: int) -> int:
    return int(chunk) * chunk_ms


def chunks_meeting(start_ms: int, end_ms: int, chunk_ms: int) -> range:
    """The chunk indexes a half-open range ``[start, end)`` touches, in order."""
    if end_ms <= start_ms:
        return range(0)
    first = chunk_index(start_ms, chunk_ms)
    last = chunk_index(end_ms - 1, chunk_ms)
    return range(first, last + 1)


def hour_index(ms: int) -> int:
    return int(ms) // MS_PER_HOUR


def day_index(ms: int) -> int:
    return int(ms) // MS_PER_DAY


def resolve_chunk_ms(
    setting: str | int | float | None,
    *,
    has_media_timeline: bool,
    duration_ms: int | None = None,
) -> int | None:
    """The lane's ``chunk_ms`` from the namespace's ``chunking`` setting.

    * ``auto`` / ``None``: 60 s on a media-timeline asset; on a file, the larger of 300 s
      and duration ÷ 40 (a 90-minute title gets 18 chunks of 300 s, an 8-hour recording
      40 of 720 s); 300 s when the duration is unknown.
    * ``<seconds>`` (a number, or a numeric string): that many seconds.
    * ``whole``: ``None`` — one chunk spanning the asset.

    Raises ``LaneTimeError`` for anything else (a namespace schema's job to prevent).
    """
    if setting is None or setting == AUTO:
        if has_media_timeline:
            return LIVE_CHUNK_MS
        if duration_ms is None or duration_ms <= 0:
            return FILE_CHUNK_MIN_MS
        return max(FILE_CHUNK_MIN_MS, -(-int(duration_ms) // FILE_CHUNK_TARGET))
    if setting == WHOLE:
        return None
    try:
        seconds = float(setting)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise LaneTimeError(
            f"chunking must be auto, whole or a number of seconds, not {setting!r}"
        ) from None
    if not seconds > 0 or seconds != int(seconds):
        raise LaneTimeError("chunking seconds must be a positive whole number")
    return int(seconds) * 1000


def check_unit_target_fits(chunk_ms: int | None, target_duration_ms: int | None) -> None:
    """A search unit never crosses a chunk edge, so the chunk must be at least one unit
    wide (checked when the lane is created)."""
    if chunk_ms is None or not target_duration_ms:
        return
    if int(target_duration_ms) > chunk_ms:
        raise LaneTimeError(
            f"the namespace's unit target ({target_duration_ms} ms) is wider than its chunk "
            f"({chunk_ms} ms); set chunking to at least the target"
        )


@dataclass(frozen=True, slots=True)
class LaneGeometry:
    """What a lane pins at its first write and reads from ``STATE`` afterwards."""

    chunk_ms: int | None  # None = whole
    origin_ns: int | None  # the timeline start when the lane was created; None for a file

    def chunk_of(self, absolute: int) -> int:
        return 0 if self.chunk_ms is None else chunk_index(absolute, self.chunk_ms)

    def chunks_for(self, start_ms: int, end_ms: int) -> range:
        if self.chunk_ms is None:
            return range(0, 1) if end_ms > start_ms else range(0)
        return chunks_meeting(start_ms, end_ms, self.chunk_ms)

    def range_only(self, *, timeline_open_or_stalled: bool, chunk_count: int) -> bool:
        """Open or stalled timeline, or more than ``RANGE_ONLY_CHUNKS`` chunks (and never a
        ``whole`` lane)."""
        if self.chunk_ms is None:
            return False
        return timeline_open_or_stalled or chunk_count > RANGE_ONLY_CHUNKS


__all__ = [
    "AUTO",
    "CHUNK_BYTES_LIMIT",
    "CHUNK_ITEMS_LIMIT",
    "FILE_CHUNK_MIN_MS",
    "FILE_CHUNK_TARGET",
    "LIVE_CHUNK_MS",
    "MS_PER_DAY",
    "MS_PER_HOUR",
    "RANGE_ONLY_CHUNKS",
    "TRANSACTION_BYTES",
    "WHOLE",
    "LaneGeometry",
    "LaneTimeError",
    "absolute_ms",
    "check_unit_target_fits",
    "chunk_index",
    "chunk_start_ms",
    "chunks_meeting",
    "day_index",
    "hour_index",
    "ms_to_ns",
    "ms_to_seconds",
    "ns_to_ms",
    "relative_seconds",
    "resolve_chunk_ms",
    "seconds_to_ms",
]
