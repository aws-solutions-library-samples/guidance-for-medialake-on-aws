"""Reading an edge's in/out point as seconds.

An edge time is written by whatever produced the link, and the shapes in the wild are
not uniform: the news-persona pipeline writes a **timecode string**
(``"00:09:29.219"``) onto ``contains-interview`` / ``has-participant``, a producer that
computed a duration writes a **number**, and DynamoDB hands numbers back as
``Decimal``. Everything that has to ORDER edges by position — "the earliest appearance
wins" — needs one reading of all three.

This is the server-side twin of the frontend's ``edgeTimeToSeconds``
(``frontend/src/shared/utils/edgeTime.ts``) and accepts exactly the same forms, so the
edge a route picks as earliest is the one the client also treats as earliest. Keep them
in step.

``None`` for anything unreadable — a negative, a NaN, an empty string, a malformed
timecode — is load-bearing rather than defensive: a caller ordering by position must be
able to tell "no position" from "position 0", because most relationship types genuinely
have no position at all.

The VERBATIM value is what goes on the wire; this is only for comparison. A route that
coerced the response value would be inventing precision the producer did not write.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

__all__ = ["EDGE_MAX_PARTS", "edge_parts", "edge_time_seconds"]

#: The most ``[{startTime, endTime}]`` entries an edge's ``parts`` carries on the wire.
#: The producer (``contains-story`` keeps the 16 longest parts in an hour) writes at most
#: this many; the cap here is what keeps a malformed producer from growing a list read.
EDGE_MAX_PARTS = 16

#: A timecode has two or three colon-separated parts (``mm:ss`` or ``hh:mm:ss``).
_MIN_PARTS = 2
_MAX_PARTS = 3


def _finite(value: float) -> float | None:
    """A non-negative, finite float, or ``None``."""
    if value != value or value in (float("inf"), float("-inf")):  # NaN / ±inf
        return None
    return value if value >= 0 else None


def edge_time_seconds(raw: object) -> float | None:
    """Seconds from an edge time value, or ``None`` when it does not read as one.

    Accepts a number (including ``Decimal``), a numeric string, and ``[hh:]mm:ss[.mmm]``.
    """
    if isinstance(raw, bool):
        # `bool` is an `int` subclass; a flag is not a position.
        return None
    if isinstance(raw, Decimal):
        try:
            return _finite(float(raw))
        except (ValueError, OverflowError, InvalidOperation):
            return None
    if isinstance(raw, (int, float)):
        return _finite(float(raw))
    if not isinstance(raw, str):
        return None

    trimmed = raw.strip()
    if not trimmed:
        return None

    if ":" not in trimmed:
        try:
            return _finite(float(trimmed))
        except ValueError:
            return None

    parts = trimmed.split(":")
    if not _MIN_PARTS <= len(parts) <= _MAX_PARTS:
        return None
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if any(number < 0 or number != number for number in numbers):
        return None
    seconds = (
        numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
        if len(parts) == _MAX_PARTS
        else numbers[0] * 60 + numbers[1]
    )
    return _finite(seconds)


def _verbatim(value: object) -> object:
    """DynamoDB's ``Decimal`` made a float; every other value untouched."""
    return float(value) if isinstance(value, Decimal) else value


def edge_parts(raw: object) -> list[dict[str, object]] | None:
    """An edge's ``parts`` metadata as ``[{"startTime", "endTime"}]``, or ``None``.

    ``parts`` is where a producer records the sub-ranges inside the edge's whole range:
    an interview broken by an ad (``part-of-story``) or a story's parts in one hour
    (``contains-story``). Each entry keeps its times VERBATIM (the client parses them,
    as it does ``startTime``); an entry whose ``startTime`` does not read as a time is
    dropped, and at most :data:`EDGE_MAX_PARTS` are returned. ``None`` when there is no
    list or nothing in it reads.
    """
    if not isinstance(raw, list):
        return None
    parts: list[dict[str, object]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        start = entry.get("startTime", entry.get("start_time"))
        if edge_time_seconds(start) is None:
            continue
        end = entry.get("endTime", entry.get("end_time"))
        parts.append({"startTime": _verbatim(start), "endTime": _verbatim(end)})
        if len(parts) >= EDGE_MAX_PARTS:
            break
    return parts or None
