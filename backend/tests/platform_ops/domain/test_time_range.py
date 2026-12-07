"""Explicit from/to ranges — the brush-to-zoom path.

Pinned: a narrower span gets a finer bucket period (the reason zoom refetches at
all); retention floors stop a finer period being asked of data CloudWatch no longer
holds; the range key round-trips; and bad ranges are refused with a reason.
"""

from datetime import UTC, datetime, timedelta

import pytest
from domain.time_range import (
    MAX_POINTS,
    RangeError,
    custom_window,
    is_custom_window,
    parse_range_params,
    period_for_range,
    resolve_window,
)

NOW = datetime(2026, 10, 3, 12, 0, tzinfo=UTC)


def _ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


class TestPeriodForRange:
    @pytest.mark.parametrize(
        ("span", "period"),
        [
            (timedelta(minutes=30), 60),
            (timedelta(hours=1), 60),
            (timedelta(hours=6), 60),
            (timedelta(hours=7), 300),
            (timedelta(days=1), 300),
            (timedelta(days=3), 900),
            (timedelta(days=7), 3600),
            (timedelta(days=30), 21600),
        ],
    )
    def test_narrower_spans_get_finer_buckets(self, span, period):
        assert period_for_range(NOW - span, NOW, now=NOW) == period

    def test_never_exceeds_the_point_budget(self):
        for hours in (1, 5, 6, 13, 50, 100, 700):
            start = _ago(hours=hours)
            period = period_for_range(start, NOW, now=NOW)
            assert hours * 3600 / period <= MAX_POINTS

    def test_one_minute_data_older_than_15_days_is_not_asked_for(self):
        start = _ago(days=20)
        assert period_for_range(start, start + timedelta(hours=1), now=NOW) == 300

    def test_five_minute_data_older_than_63_days_is_not_asked_for(self):
        start = _ago(days=70)
        assert period_for_range(start, start + timedelta(hours=1), now=NOW) == 3600


class TestParseRangeParams:
    def test_neither_parameter_means_use_the_window_label(self):
        assert parse_range_params(None, None, now=NOW) is None

    def test_iso_and_epoch_inputs_produce_the_same_key(self):
        start, end = _ago(hours=2), _ago(hours=1)
        iso = parse_range_params(start.isoformat().replace("+00:00", "Z"), end.isoformat(), now=NOW)
        epoch = parse_range_params(str(int(start.timestamp())), str(int(end.timestamp())), now=NOW)
        assert iso == epoch == custom_window(int(start.timestamp()), int(end.timestamp()))
        assert is_custom_window(iso)

    def test_an_end_a_little_in_the_future_is_clamped_to_now(self):
        key = parse_range_params(
            _ago(hours=1).isoformat(), (NOW + timedelta(seconds=30)).isoformat(), now=NOW
        )
        assert key.endswith(f"-{int(NOW.timestamp())}")

    @pytest.mark.parametrize(
        ("raw_from", "raw_to", "reason"),
        [
            ("2026-10-03T10:00:00Z", None, "together"),
            ("yesterday", "2026-10-03T11:00:00Z", "ISO-8601"),
            ("2026-10-03T10:00:00", "2026-10-03T11:00:00", "timezone"),
            ("2026-10-03T11:00:00Z", "2026-10-03T10:00:00Z", "earlier"),
            ("2026-10-03T11:00:00Z", "2026-10-03T11:05:00Z", "at least"),
            ("2026-08-01T00:00:00Z", "2026-10-03T00:00:00Z", "at most"),
            ("2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z", "retains"),
            ("2026-10-03T11:00:00Z", "2026-10-03T13:00:00Z", "future"),
        ],
    )
    def test_bad_ranges_are_refused_with_a_reason(self, raw_from, raw_to, reason):
        with pytest.raises(RangeError, match=reason):
            parse_range_params(raw_from, raw_to, now=NOW)


class TestResolveWindow:
    def test_labels_resolve_as_before(self):
        start, end, period = resolve_window("24h", now=NOW)
        assert period == 300
        assert end == NOW
        assert (end - start) >= timedelta(hours=24)

    def test_a_custom_range_starts_on_its_period_grid(self):
        start = _ago(hours=2) + timedelta(seconds=37)
        key = custom_window(int(start.timestamp()), int(NOW.timestamp()))
        resolved_start, resolved_end, period = resolve_window(key, now=NOW)
        assert period == 60
        assert int(resolved_start.timestamp()) % period == 0
        assert resolved_start <= start
        assert resolved_end == NOW
