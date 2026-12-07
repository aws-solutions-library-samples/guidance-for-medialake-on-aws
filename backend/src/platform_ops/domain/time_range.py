"""Explicit ``from``/``to`` ranges for the observability views — brush-to-zoom.

The views were built on five window labels (``1h`` … ``30d``), each with a fixed
bucket period. Zooming into part of a 24-hour timeline with only those labels would
just stretch 5-minute buckets wider; the point of zooming is to see *finer* buckets.
So a zoomed view asks for an explicit range, and the period is chosen from the
range's span.

**One string key.** A custom range travels through the service as a window string,
``range:<startEpoch>-<endEpoch>``, alongside the labels. Every layer that keys on the
window — the in-memory compose cache, the metric fetch caches, the ``window`` field
of each payload — then handles a zoomed view without a second code path, and two
operators zooming to the same range share a cache entry. The persisted snapshot
cache is the exception: it is for the five labels the page opens on, and is
bypassed for custom ranges (see :func:`is_custom_window`).

**Period by span, floored by retention.** The smallest bucket that keeps a series
under :data:`MAX_POINTS` datapoints, but never finer than CloudWatch still holds for
the range's start: 1-minute data is kept 15 days, 5-minute data 63 days, hourly
data 455 days. Asking for 60-second buckets over a range that starts three weeks
ago returns nothing for most of it — and an empty bucket scores "unknown", which
would paint a zoomed view grey for a retention reason the operator cannot see.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta

from shared_utilities.metrics_gateway import WINDOW_SECONDS, resolve_time_range

__all__ = [
    "CUSTOM_WINDOW_PREFIX",
    "MAX_LOOKBACK_SECONDS",
    "MAX_POINTS",
    "MAX_SPAN_SECONDS",
    "MIN_SPAN_SECONDS",
    "RangeError",
    "custom_window",
    "is_custom_window",
    "parse_range_params",
    "period_for_range",
    "resolve_window",
]

CUSTOM_WINDOW_PREFIX = "range:"

#: Ceiling on datapoints per series — the same budget the label periods were sized to.
MAX_POINTS = 360

#: Bucket periods a range may use, finest first. Multiples of 60 as CloudWatch
#: requires above one minute; each divides the next so bucket grids nest.
_PERIODS = (60, 300, 900, 3600, 21600)

#: ``(age of the range start, finest period CloudWatch still holds)``.
_RETENTION_FLOORS = (
    (15 * 86400, 60),
    (63 * 86400, 300),
    (455 * 86400, 3600),
)

#: Ten one-minute buckets: narrower than this is a stray drag, not a question.
MIN_SPAN_SECONDS = 600
#: The widest label. A wider custom range has no use the labels don't cover.
MAX_SPAN_SECONDS = WINDOW_SECONDS["30d"]
#: CloudWatch keeps metrics 15 months; nothing older can be shown.
MAX_LOOKBACK_SECONDS = 455 * 86400
#: Clock skew allowance for an ``end`` a browser computed as "now".
_FUTURE_TOLERANCE_SECONDS = 300

_CUSTOM = re.compile(r"^range:(?P<start>\d{9,11})-(?P<end>\d{9,11})$")


class RangeError(ValueError):
    """A requested range the service will not answer. The message is user-facing."""


def custom_window(start_epoch: int, end_epoch: int) -> str:
    """Encode a range as the window key it travels under."""
    return f"{CUSTOM_WINDOW_PREFIX}{start_epoch}-{end_epoch}"


def is_custom_window(window: str) -> bool:
    return window.startswith(CUSTOM_WINDOW_PREFIX)


def _parse_instant(raw: str, name: str) -> datetime:
    """An ISO-8601 instant (``Z`` or offset) or epoch seconds."""
    text = raw.strip()
    try:
        if text.isdigit():
            return datetime.fromtimestamp(int(text), tz=UTC)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError) as error:
        raise RangeError(f"{name} must be an ISO-8601 time or epoch seconds") from error
    if parsed.tzinfo is None:
        raise RangeError(f"{name} must include a timezone (for example a trailing Z)")
    return parsed.astimezone(UTC)


def parse_range_params(
    raw_from: str | None,
    raw_to: str | None,
    *,
    now: datetime | None = None,
) -> str | None:
    """Validate ``from``/``to`` query parameters into a window key.

    Returns ``None`` when neither is supplied (the caller then reads ``window``).
    Supplying one without the other is an error rather than "from until now": a
    half-specified range is far more likely a client bug than an intent.

    Raises:
        RangeError: for an unparseable, inverted, too narrow, too wide or too old
            range. An ``end`` slightly in the future is clamped to now.
    """
    if not raw_from and not raw_to:
        return None
    if not raw_from or not raw_to:
        raise RangeError("from and to must be supplied together")

    current = now or datetime.now(UTC)
    start = _parse_instant(raw_from, "from")
    end = _parse_instant(raw_to, "to")

    if end > current + timedelta(seconds=_FUTURE_TOLERANCE_SECONDS):
        raise RangeError("to must not be in the future")
    end = min(end, current)
    if start >= end:
        raise RangeError("from must be earlier than to")

    span = (end - start).total_seconds()
    if span < MIN_SPAN_SECONDS:
        raise RangeError(f"range must span at least {MIN_SPAN_SECONDS // 60} minutes")
    if span > MAX_SPAN_SECONDS:
        raise RangeError(f"range must span at most {MAX_SPAN_SECONDS // 86400} days")
    if (current - start).total_seconds() > MAX_LOOKBACK_SECONDS:
        raise RangeError("from is older than CloudWatch retains metrics (15 months)")

    return custom_window(int(start.timestamp()), int(end.timestamp()))


def period_for_range(start: datetime, end: datetime, *, now: datetime | None = None) -> int:
    """The finest period that fits :data:`MAX_POINTS` and CloudWatch retention."""
    current = now or datetime.now(UTC)
    span = max(1.0, (end - start).total_seconds())
    age = (current - start).total_seconds()
    floor = _PERIODS[-1]
    for max_age, period in _RETENTION_FLOORS:
        if age <= max_age:
            floor = period
            break
    for period in _PERIODS:
        if period >= floor and math.ceil(span / period) <= MAX_POINTS:
            return period
    return _PERIODS[-1]


def resolve_window(
    window: str,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime, int]:
    """``(start, end, period)`` for a label or a custom-range key.

    Labels delegate to :func:`resolve_time_range` unchanged. A custom range's start
    is floored to the period grid for the same reason the labels' are —
    ``GetMetricData`` anchors its datapoints to ``StartTime``, and an unaligned start
    makes every bucket lookup miss.
    """
    match = _CUSTOM.match(window)
    if not match:
        return resolve_time_range(window, now=now)
    start = datetime.fromtimestamp(int(match["start"]), tz=UTC)
    end = datetime.fromtimestamp(int(match["end"]), tz=UTC)
    period = period_for_range(start, end, now=now)
    start_epoch = int(start.timestamp())
    start_epoch -= start_epoch % period
    return datetime.fromtimestamp(start_epoch, tz=UTC), end, period
