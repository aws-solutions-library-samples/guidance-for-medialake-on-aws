"""Tests for time_utils module — ISO format, epoch round-trip, TTL, expiry."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.time_utils import (
    duration_ms,
    epoch_ms,
    epoch_to_iso,
    from_iso,
    is_expired,
    iso_to_epoch,
    reverse_timestamp,
    time_ago,
    to_iso,
    ttl_from_now,
    utc_iso,
    utc_now,
)


class TestUtcNow:
    """Test utc_now() returns timezone-aware UTC datetime."""

    def test_returns_utc(self):
        now = utc_now()
        assert now.tzinfo is not None
        assert now.tzinfo == UTC


class TestUtcIso:
    """Test utc_iso() ISO 8601 formatting."""

    def test_ends_with_z(self):
        result = utc_iso()
        assert result.endswith("Z")

    def test_parseable(self):
        result = utc_iso()
        parsed = from_iso(result)
        assert isinstance(parsed, datetime)


class TestToIso:
    """Test to_iso() datetime conversion."""

    def test_aware_datetime(self):
        dt = datetime(2025, 1, 15, 10, 30, tzinfo=UTC)
        result = to_iso(dt)
        assert result.endswith("Z")
        assert "2025-01-15" in result

    def test_naive_datetime_assumed_utc(self):
        dt = datetime(2025, 1, 15, 10, 30)
        result = to_iso(dt)
        assert result.endswith("Z")


class TestFromIso:
    """Test from_iso() parsing."""

    def test_z_suffix(self):
        result = from_iso("2025-01-15T10:30:00Z")
        assert result.year == 2025
        assert result.tzinfo is not None

    def test_offset_format(self):
        result = from_iso("2025-01-15T10:30:00+00:00")
        assert result.year == 2025


class TestTtlFromNow:
    """Test DynamoDB TTL calculation."""

    def test_days(self):
        ttl = ttl_from_now(days=10)
        expected = int((datetime.now(UTC) + timedelta(days=10)).timestamp())
        assert abs(ttl - expected) <= 1

    def test_hours(self):
        ttl = ttl_from_now(hours=2)
        expected = int((datetime.now(UTC) + timedelta(hours=2)).timestamp())
        assert abs(ttl - expected) <= 1

    def test_minutes(self):
        ttl = ttl_from_now(minutes=30)
        now_epoch = int(datetime.now(UTC).timestamp())
        assert ttl > now_epoch


class TestReverseTimestamp:
    """Test reverse timestamp for newest-first sort keys."""

    def test_format(self):
        result = reverse_timestamp()
        assert len(result) == 13
        assert result.isdigit()

    def test_ordering(self):
        """Earlier calls produce larger values (newest-first)."""
        ts1 = reverse_timestamp()
        time.sleep(0.002)
        ts2 = reverse_timestamp()
        assert ts1 > ts2  # Earlier = larger = sorts first


class TestEpochMs:
    """Test epoch_ms() millisecond timestamp."""

    def test_returns_int(self):
        result = epoch_ms()
        assert isinstance(result, int)
        assert result > 0

    def test_reasonable_value(self):
        result = epoch_ms()
        assert result > 1_700_000_000_000  # After 2023


class TestDurationMs:
    """Test duration_ms() elapsed time calculation."""

    def test_positive_duration(self):
        start = time.perf_counter()
        time.sleep(0.01)
        elapsed = duration_ms(start)
        assert elapsed > 0


class TestIsExpired:
    """Test is_expired() with multiple formats."""

    def test_expired_epoch(self):
        past = int((datetime.now(UTC) - timedelta(hours=1)).timestamp())
        assert is_expired(past) is True

    def test_not_expired_epoch(self):
        future = int((datetime.now(UTC) + timedelta(hours=1)).timestamp())
        assert is_expired(future) is False

    def test_expired_iso_string(self):
        past = to_iso(datetime.now(UTC) - timedelta(hours=1))
        assert is_expired(past) is True

    def test_expired_datetime(self):
        past = datetime.now(UTC) - timedelta(hours=1)
        assert is_expired(past) is True

    def test_naive_datetime(self):
        past = datetime.utcnow() - timedelta(hours=1)
        assert is_expired(past) is True


class TestTimeAgo:
    """Test human-readable relative time."""

    def test_just_now(self):
        assert time_ago(datetime.now(UTC)) == "just now"

    def test_minutes_ago(self):
        dt = datetime.now(UTC) - timedelta(minutes=5)
        assert time_ago(dt) == "5 minutes ago"

    def test_hours_ago(self):
        dt = datetime.now(UTC) - timedelta(hours=3)
        assert time_ago(dt) == "3 hours ago"

    def test_days_ago(self):
        dt = datetime.now(UTC) - timedelta(days=2)
        assert time_ago(dt) == "2 days ago"

    def test_singular(self):
        dt = datetime.now(UTC) - timedelta(minutes=1, seconds=30)
        assert time_ago(dt) == "1 minute ago"


class TestEpochIsoRoundTrip:
    """Test epoch_to_iso and iso_to_epoch."""

    def test_epoch_to_iso(self):
        result = epoch_to_iso(1705312000)
        assert result.endswith("Z")
        assert "2024" in result

    def test_iso_to_epoch(self):
        result = iso_to_epoch("2024-01-15T10:00:00Z")
        assert isinstance(result, int)

    def test_round_trip(self):
        epoch = 1705312000
        iso_str = epoch_to_iso(epoch)
        back = iso_to_epoch(iso_str)
        assert back == epoch


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestTimeUtilsProperties:
    """Property-based tests for time utilities."""

    @settings(max_examples=100)
    @given(st.just(None))
    def test_utc_iso_always_ends_with_z(self, _):
        """utc_iso() always ends with Z."""
        assert utc_iso().endswith("Z")

    @settings(max_examples=100)
    @given(
        epoch=st.integers(
            min_value=0,
            max_value=int(datetime(2200, 1, 1, tzinfo=UTC).timestamp()),
        )
    )
    def test_epoch_iso_round_trip(self, epoch: int):
        """epoch_to_iso then iso_to_epoch is identity."""
        iso_str = epoch_to_iso(epoch)
        back = iso_to_epoch(iso_str)
        assert back == epoch

    @settings(max_examples=100)
    @given(
        days=st.integers(min_value=0, max_value=365),
        hours=st.integers(min_value=0, max_value=23),
    )
    def test_ttl_from_now_is_in_future(self, days: int, hours: int):
        """ttl_from_now always returns a future epoch."""
        if days == 0 and hours == 0:
            return  # Skip zero delta
        ttl = ttl_from_now(days=days, hours=hours)
        now_epoch = int(datetime.now(UTC).timestamp())
        assert ttl > now_epoch

    @settings(max_examples=50)
    @given(st.just(None))
    def test_reverse_timestamp_is_13_digits(self, _):
        """reverse_timestamp always returns 13-digit string."""
        result = reverse_timestamp()
        assert len(result) == 13
        assert result.isdigit()
