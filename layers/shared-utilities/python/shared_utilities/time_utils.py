"""Time and date utilities for Media Lake Lambda functions.

Provides canonical timestamp formatting, TTL calculation, and duration
measurement. Eliminates the scattered datetime.now(UTC).isoformat()
.replace("+00:00", "Z") pattern found across all handlers.

Usage:
    from shared_utilities.time_utils import utc_iso, ttl_from_now, reverse_timestamp

    timestamp = utc_iso()                    # "2025-01-15T10:30:00Z"
    ttl = ttl_from_now(days=10)              # epoch int for DynamoDB TTL
    sort_key = reverse_timestamp()           # newest-first DynamoDB sort key
"""

import time
from datetime import UTC, datetime, timedelta


def utc_now() -> datetime:
    """Get current UTC datetime.

    Returns:
        Timezone-aware datetime in UTC.
    """
    return datetime.now(UTC)


def utc_iso() -> str:
    """Get current UTC time as ISO 8601 string with Z suffix.

    Returns:
        ISO timestamp like "2025-01-15T10:30:00.123456Z"
    """
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def to_iso(dt: datetime) -> str:
    """Convert a datetime to ISO 8601 string with Z suffix.

    Handles both timezone-aware and naive datetimes. Naive datetimes
    are assumed to be UTC.

    Args:
        dt: Datetime to convert.

    Returns:
        ISO timestamp with Z suffix.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat().replace("+00:00", "Z")


def from_iso(s: str) -> datetime:
    """Parse an ISO 8601 string to a timezone-aware UTC datetime.

    Handles both Z suffix and +00:00 offset formats.

    Args:
        s: ISO timestamp string.

    Returns:
        Timezone-aware datetime in UTC.

    Raises:
        ValueError: If the string cannot be parsed.
    """
    s = s.replace("Z", "+00:00")
    return datetime.fromisoformat(s)


def ttl_from_now(*, hours: int = 0, days: int = 0, minutes: int = 0) -> int:
    """Calculate a DynamoDB TTL epoch timestamp from now.

    Args:
        hours: Hours from now.
        days: Days from now.
        minutes: Minutes from now.

    Returns:
        Unix epoch timestamp (seconds) for DynamoDB TTL attribute.
    """
    delta = timedelta(hours=hours, days=days, minutes=minutes)
    return int((datetime.now(UTC) + delta).timestamp())


def reverse_timestamp() -> str:
    """Generate a reverse timestamp for newest-first DynamoDB sort keys.

    Uses millisecond precision with zero-padding to 13 digits.
    Max timestamp is year ~2286, giving plenty of headroom.

    Returns:
        Zero-padded string like "9999998765432" (newest items sort first).
    """
    max_ts = 9999999999999
    current_ts = int(time.time() * 1000)
    return str(max_ts - current_ts).zfill(13)


def epoch_ms() -> int:
    """Get current time as milliseconds since epoch.

    Useful for CloudWatch metrics timestamps and DynamoDB number fields.

    Returns:
        Current time in milliseconds.
    """
    return int(time.time() * 1000)


def duration_ms(start_time: float) -> float:
    """Calculate elapsed milliseconds since a perf_counter start.

    Usage:
        start = time.perf_counter()
        # ... do work ...
        elapsed = duration_ms(start)
        logger.info("Query took", extra={"duration_ms": elapsed})

    Args:
        start_time: Value from time.perf_counter().

    Returns:
        Elapsed time in milliseconds.
    """
    return (time.perf_counter() - start_time) * 1000


def is_expired(expiry: int | float | str | datetime) -> bool:
    """Check if a timestamp or TTL has passed.

    Accepts multiple formats:
    - int/float: Unix epoch seconds (DynamoDB TTL)
    - str: ISO 8601 timestamp
    - datetime: Direct comparison

    Args:
        expiry: Expiration value in any supported format.

    Returns:
        True if the expiry time is in the past.
    """
    now = datetime.now(UTC)

    if isinstance(expiry, int | float):
        return datetime.fromtimestamp(expiry, tz=UTC) < now
    if isinstance(expiry, str):
        return from_iso(expiry) < now
    if isinstance(expiry, datetime):
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return expiry < now
    return False


def time_ago(dt: datetime) -> str:
    """Get a human-readable relative time string for logs and audit.

    Args:
        dt: Datetime to compare against now.

    Returns:
        String like "2 hours ago", "3 days ago", "just now".
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)

    delta = datetime.now(UTC) - dt
    seconds = int(delta.total_seconds())

    if seconds < 60:
        return "just now"
    if seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    if seconds < 86400:
        hours = seconds // 3600
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = seconds // 86400
    return f"{days} day{'s' if days != 1 else ''} ago"


def epoch_to_iso(epoch: int) -> str:
    """Convert Unix epoch seconds to ISO 8601 UTC string with Z suffix.

    Args:
        epoch: Unix timestamp in seconds.

    Returns:
        ISO 8601 string like ``2026-04-15T20:00:00Z``.
    """
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def iso_to_epoch(iso_str: str) -> int:
    """Convert ISO 8601 UTC string to Unix epoch seconds.

    Args:
        iso_str: ISO 8601 string, may end with ``Z`` or ``+00:00``.

    Returns:
        Unix timestamp in seconds (truncated to int).
    """
    return int(datetime.fromisoformat(iso_str.replace("Z", "+00:00")).timestamp())
