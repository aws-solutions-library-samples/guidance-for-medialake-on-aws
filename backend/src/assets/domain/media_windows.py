"""Media windows: the platform's "new media is ready" increment on a growing timeline.

A live-source asset's media arrives over time. Whoever analyses it needs a deterministic,
bounded unit to work on, announced exactly once: a **window**, ``[k·W, (k+1)·W)`` on the
source's own timeline, aligned to its zero so every writer and every reader draws the
same grid. The assets service plans them from the media timeline the connector reports
(``PUT /assets/{id}/media-timeline``) — the connector knows nothing about windows, so
every live-source type, and anything else that reports a growing timeline, gets them.

* ``W`` is the timeline's ``window_seconds`` (the writer may set it; default
  :data:`DEFAULT_WINDOW_SECONDS`).
* A window is announced once its end is at or before the head. When the timeline is
  complete, the partial tail ``[cursor, end)`` is announced too.
* ``window_cursor`` (stored on the timeline) is where announcing stopped; the next write
  continues from it. At most :data:`MAX_WINDOWS_PER_WRITE` windows per write, so a long
  backlog is announced across successive writes rather than in one burst.
* **Placement.** A window belongs to the asset whose timeline it is analysed as: the
  derived asset whose range covers it when the source has one (so the slices land on
  the durable asset and a once-per-asset consumer can filter on ``first_window``),
  else the source asset. A window that straddles a derived asset's boundary is
  announced in pieces, one per covering asset, the uncovered rest on the source.
* ``window_id`` is a digest of ``(asset_id, start, end)``; the event id and the pipeline
  execution name derive from it, which is the idempotency: a re-announced window starts
  nothing twice.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from domain.media_timeline import (
    DEFAULT_WINDOW_SECONDS,
    MAX_WINDOW_SECONDS,
    MIN_WINDOW_SECONDS,
)

MAX_WINDOWS_PER_WRITE = 60

_NANOS = 1_000_000_000


@dataclass(frozen=True, slots=True)
class Window:
    """One announced piece of media: ``[start, end)`` in ns, placed on ``asset_id``."""

    asset_id: str
    start: int
    end: int
    #: The rule whose derived asset this window is placed on; ``None`` on the source.
    rule_id: str | None
    #: The first window placed on ``asset_id`` (the one containing a derived asset's
    #: start, or the source's very first).
    first_window: bool
    #: Where ``asset_id``'s own timeline starts (its zero), in ns: a derived asset's
    #: derivation start, else the source's timeline start. ``None`` when the placer
    #: did not know it (the announcer then uses the source's).
    timeline_start: int | None = None

    @property
    def window_id(self) -> str:
        return window_id(self.asset_id, self.start, self.end)


def window_id(asset_id: str, start: int, end: int) -> str:
    digest = hashlib.sha256(f"{asset_id}|{start}|{end}".encode()).hexdigest()
    return digest[:40]


def grid_windows(
    *,
    cursor: int | None,
    start: int,
    head: int,
    end: int | None,
    window_ns: int,
    limit: int = MAX_WINDOWS_PER_WRITE,
) -> tuple[list[tuple[int, int]], int | None]:
    """The grid windows now fully covered, and the cursor after announcing them.

    ``cursor`` is where the last write stopped (``None`` before the first). The first
    window begins at the first grid line at or after ``start``; windows end at or before
    ``head``; when ``end`` is set the tail ``[cursor, end)`` closes the series. Returns
    ``([], cursor)`` when nothing new is covered.
    """
    if window_ns <= 0:
        raise ValueError("window_ns must be positive")
    position = cursor if cursor is not None else -(-start // window_ns) * window_ns
    if cursor is not None and cursor % window_ns:
        # The grid changed (a new window size): continue from the next grid line.
        position = -(-cursor // window_ns) * window_ns
    out: list[tuple[int, int]] = []
    while len(out) < limit and position + window_ns <= head:
        out.append((position, position + window_ns))
        position += window_ns
    if end is not None and len(out) < limit and position < end <= head:
        out.append((position, end))
        position = end
    return out, (position if out else cursor)


def place(
    pieces: Sequence[tuple[int, int]],
    *,
    source_asset_id: str,
    ranges: Iterable[Mapping[str, Any]],
    source_had_windows: bool,
) -> list[Window]:
    """Place grid windows on the derived assets covering them, else on the source.

    ``ranges`` is :func:`domain.derivation.derived_ranges` of the source (ns ints). Every
    derived asset whose range meets a window gets the overlap (two rules covering the
    same media each get it); whatever no range covers is the source's own. A window's
    ``first_window`` on a derived asset is the piece containing that asset's ``start``;
    on the source it is the first window ever placed there.
    """
    covering = sorted(ranges, key=lambda r: (int(r["start"]), str(r["asset_id"])))
    out: list[Window] = []
    source_first_pending = not source_had_windows
    for w_start, w_end in pieces:
        covered: list[tuple[int, int]] = []
        for rng in covering:
            r_start, r_end = int(rng["start"]), int(rng["end"])
            lo, hi = max(w_start, r_start), min(w_end, r_end)
            if lo >= hi:
                continue
            out.append(
                Window(
                    str(rng["asset_id"]),
                    lo,
                    hi,
                    str(rng.get("rule_id") or "") or None,
                    lo <= r_start < hi,
                    timeline_start=r_start,
                )
            )
            covered.append((lo, hi))
        for lo, hi in _uncovered(w_start, w_end, covered):
            out.append(Window(source_asset_id, lo, hi, None, source_first_pending))
            source_first_pending = False
    return out


def _uncovered(start: int, end: int, covered: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """``[start, end)`` minus the union of ``covered``, in order."""
    out: list[tuple[int, int]] = []
    position = start
    for lo, hi in sorted(covered):
        if lo > position:
            out.append((position, lo))
        position = max(position, hi)
    if position < end:
        out.append((position, end))
    return out


def window_ns_of(window_seconds: object) -> int:
    """The timeline's window size in ns (``DEFAULT_WINDOW_SECONDS`` when unset)."""
    seconds = int(window_seconds) if window_seconds else DEFAULT_WINDOW_SECONDS
    return seconds * _NANOS


__all__ = [
    "DEFAULT_WINDOW_SECONDS",
    "MAX_WINDOWS_PER_WRITE",
    "MAX_WINDOW_SECONDS",
    "MIN_WINDOW_SECONDS",
    "Window",
    "grid_windows",
    "place",
    "window_id",
    "window_ns_of",
]
