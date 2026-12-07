"""Instants and ISO-8601 durations for the runtime table.

Every stored instant uses one fixed-width UTC format (``2026-11-07T21:37:35.697000Z``)
because ``deadline_at`` is the sort key of ``status-index`` and the reconcile job compares
it lexicographically: a value without microseconds (``…:35Z``) would sort after one with
them (``…:35.1Z``) at the same second. Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, PlainSerializer

__all__ = [
    "MAX_PLAN_DEADLINE",
    "DEFAULT_PLAN_DEADLINE",
    "Duration",
    "UtcDateTime",
    "epoch_seconds",
    "format_instant",
    "parse_duration",
]

_DURATION = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$",
)


def parse_duration(value: str) -> timedelta:
    """Parse the ISO-8601 subset the placement policy uses: ``PnDTnHnMnS``, positive.

    Years, months and weeks are refused: their length is calendar-dependent, and a
    rollout deadline must be an exact bound.
    """
    match = _DURATION.match(value) if isinstance(value, str) else None
    if not match or value in ("P", "PT") or value.endswith("T"):
        raise ValueError(f"{value!r} is not an ISO-8601 duration of the form PnDTnHnMnS")
    parts = {k: int(v) for k, v in match.groupdict().items() if v is not None}
    delta = timedelta(
        days=parts.get("d", 0),
        hours=parts.get("h", 0),
        minutes=parts.get("m", 0),
        seconds=parts.get("s", 0),
    )
    if delta <= timedelta(0):
        raise ValueError(f"{value!r} must be a positive duration")
    return delta


def _check_duration(value: str) -> str:
    parse_duration(value)
    return value


#: An ISO-8601 duration string, validated on parse and stored as written.
Duration = Annotated[str, AfterValidator(_check_duration)]

DEFAULT_PLAN_DEADLINE = "PT8H"
MAX_PLAN_DEADLINE = timedelta(hours=24)


def format_instant(at: datetime) -> str:
    """The one stored instant format: UTC, microseconds, ``Z``."""
    if at.tzinfo is None:
        raise ValueError("instants must be timezone-aware")
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _to_utc(at: datetime) -> datetime:
    if at.tzinfo is None:
        raise ValueError("instants must be timezone-aware")
    return at.astimezone(UTC)


#: A timezone-aware instant, normalized to UTC, serialized with :func:`format_instant`.
UtcDateTime = Annotated[
    datetime,
    AfterValidator(_to_utc),
    PlainSerializer(format_instant, return_type=str, when_used="json"),
]


def epoch_seconds(at: datetime) -> int:
    """A DynamoDB TTL value."""
    return int(_to_utc(at).timestamp())
