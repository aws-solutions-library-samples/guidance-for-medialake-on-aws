"""How a live source's media time maps to wall time.

A source's media time is an epoch count, and a store stamps it in one of two ways:

* ``epoch_tai``: TAI seconds from the Unix epoch (the TAMS standard), which runs
  :data:`TAI_UTC_OFFSET_SECONDS` ahead of UTC;
* ``epoch_utc``: Unix time.

Which one is the store's is the connector's setting, as is ``offsetSeconds``: seconds
added on top, for a store whose stamps trail or lead the air time by a fixed amount.
The clock travels as ``{"kind": ..., "offsetSeconds": ...}`` (``offset_seconds`` on a
stored row). Any other kind, or none, has no wall time.

``wall = media + wall_delta``. Everything that shows a time of day, measures lag, or
cuts a source on the hour reads the clock through this module, so they agree.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

NANOS = 1_000_000_000

#: TAI - UTC since 2017-01-01 (no leap second has been announced since).
TAI_UTC_OFFSET_SECONDS = 37

EPOCH_TAI = "epoch_tai"
EPOCH_UTC = "epoch_utc"
#: The clocks whose media time is wall time.
WALL_CLOCK_KINDS = (EPOCH_UTC, EPOCH_TAI)

#: The bounds a connector's ``clockOffsetSeconds`` setting is held to: a day either way.
OFFSET_SECONDS = (-86_400, 86_400)


def clock_from(kind: Any, offset_seconds: Any = None) -> dict[str, Any] | None:
    """The wire clock ``{kind, offsetSeconds?}`` for a stored kind and offset, or ``None``
    when there is no kind."""
    if not isinstance(kind, str) or not kind:
        return None
    clock: dict[str, Any] = {"kind": kind}
    offset = _number(offset_seconds)
    if offset:
        clock["offsetSeconds"] = offset
    return clock


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def wall_delta_seconds(clock: Mapping[str, Any] | None) -> float | None:
    """Seconds to add to media time to get UTC wall time, or ``None`` for a clock with
    no wall time."""
    if not isinstance(clock, Mapping):
        return None
    kind = clock.get("kind")
    if kind not in WALL_CLOCK_KINDS:
        return None
    offset = _number(clock.get("offsetSeconds"))
    if offset is None:
        offset = _number(clock.get("offset_seconds")) or 0.0
    return offset - (TAI_UTC_OFFSET_SECONDS if kind == EPOCH_TAI else 0)


def wall_delta_ns(clock: Mapping[str, Any] | None) -> int:
    """:func:`wall_delta_seconds` in nanoseconds; ``0`` for a clock with no wall time
    (its media time is then read as it stands)."""
    seconds = wall_delta_seconds(clock)
    return 0 if seconds is None else round(seconds * NANOS)


__all__ = [
    "EPOCH_TAI",
    "EPOCH_UTC",
    "NANOS",
    "OFFSET_SECONDS",
    "TAI_UTC_OFFSET_SECONDS",
    "WALL_CLOCK_KINDS",
    "clock_from",
    "wall_delta_ns",
    "wall_delta_seconds",
]
