"""Timeline scoring — the properties that make a band honest.

Most of these tests exist to pin decisions that are easy to "simplify" into a lie:
an absent datapoint is not a zero, an idle domain is not healthy, and the trailing
bucket of any window is empty because CloudWatch publishes late.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from domain.timeline import (
    ERROR_COUNT_REFERENCE_PERIOD_SECONDS,
    MS_PER_SECOND,
    BandSegment,
    DomainSeries,
    align_down,
    band_from_rank,
    bucket_axis,
    collapse_segments,
    platform_row,
    reported_band_issues,
    signals_at,
    thresholds_for_period,
    timeline_row,
)

from shared_utilities.health import BAND_RANK, DEFAULT_THRESHOLDS, HealthBand

NOON = datetime(2026, 7, 28, 12, 0, tzinfo=UTC)


class TestBucketAxis:
    """The axis is generated, not derived from whatever CloudWatch returned."""

    def test_aligns_to_period_multiples(self):
        """CloudWatch aligns datapoints to epoch multiples of the period.

        An axis generated from a raw window start would be offset from the data and
        every timestamp lookup would miss, silently scoring the whole platform as
        unreported.
        """
        assert align_down(1_000_000_037, 60) == 1_000_000_020
        # Already aligned: 1_000_000_020 is 16_666_667 * 60, so it is left alone.
        assert align_down(1_000_000_020, 60) == 1_000_000_020

    def test_zero_period_is_a_no_op_rather_than_a_crash(self):
        assert align_down(123, 0) == 123

    def test_covers_the_window_at_the_requested_resolution(self):
        axis = bucket_axis(NOON - timedelta(hours=1), NOON, 300)
        assert len(axis) == 12
        assert axis[0] == "2026-07-28T11:00:00Z"
        assert axis[-1] == "2026-07-28T11:55:00Z"

    def test_every_timestamp_is_utc_with_a_z_suffix(self):
        """The frontend parses these with `new Date(...)`; a naive string would be
        interpreted in the browser's local zone and shift the whole timeline."""
        assert all(
            stamp.endswith("Z") for stamp in bucket_axis(NOON - timedelta(hours=1), NOON, 60)
        )

    def test_an_empty_window_yields_no_buckets(self):
        assert bucket_axis(NOON, NOON, 60) == []
        assert bucket_axis(NOON, NOON - timedelta(hours=1), 60) == []

    def test_a_domain_with_no_data_still_gets_a_full_window(self):
        """The axis is arithmetic precisely so an idle platform renders a full window
        of `unknown` rather than an empty or silently-shortened timeline."""
        axis = bucket_axis(NOON - timedelta(hours=1), NOON, 300)
        row, bands = timeline_row("silent", DomainSeries(), axis)
        assert len(bands) == 12
        assert set(bands) == {HealthBand.UNKNOWN}
        assert row.current is HealthBand.UNKNOWN


class TestReportedVersusAbsent:
    """A present zero is a measurement. An absent key is an absence of evidence."""

    def test_a_present_zero_counts_as_reported(self):
        assert DomainSeries(invocations={"t": 0.0}).reported_at("t") is True

    def test_an_absent_key_does_not(self):
        assert DomainSeries(invocations={"t": 0.0}).reported_at("other") is False

    def test_any_signal_is_enough_to_count_as_reported(self):
        """A domain with no Lambdas but a queue still has health worth scoring."""
        assert DomainSeries(queue_depth={"t": 3.0}).reported_at("t") is True
        assert DomainSeries(dlq_depth={"t": 1.0}).reported_at("t") is True

    def test_an_unreported_bucket_scores_unknown_not_healthy(self):
        """Defaulting silence to green is the exact failure the vocabulary exists to
        prevent: a service that stopped reporting would start looking fine."""
        _, bands = timeline_row("d", DomainSeries(invocations={"t1": 5.0}), ["t1", "t2"])
        assert bands == [HealthBand.HEALTHY, HealthBand.UNKNOWN]

    def test_an_unreported_bucket_does_not_evaluate_other_signals(self):
        signals = signals_at(DomainSeries(), "t")
        assert signals.reported is False


class TestErrorRate:
    """Rate *and* count. Rate alone diluted a busy domain's real failures into green
    while the per-function alarm fired; count alone would page a busy domain on noise.
    Both are scored and the worse wins."""

    def test_rate_is_errors_over_invocations(self):
        signals = signals_at(
            DomainSeries(invocations={"t": 200.0}, errors={"t": 50.0}),
            "t",
        )
        assert signals.error_rate == pytest.approx(0.25)

    def test_the_raw_count_is_carried_too(self):
        signals = signals_at(
            DomainSeries(invocations={"t": 200.0}, errors={"t": 50.0}),
            "t",
        )
        assert signals.error_count == 50

    def test_a_busy_domain_with_alarm_level_errors_is_red(self):
        """0.6% error rate — under both rate thresholds — but 6 errors in a bucket
        is above the alarm's count. The row turns red where the marker fires."""
        row, _ = timeline_row(
            "d",
            DomainSeries(invocations={"t": 1000.0}, errors={"t": 6.0}),
            ["t"],
        )
        assert row.current is HealthBand.ERROR
        assert [issue["type"] for issue in row.issues] == ["error_count"]

    def test_a_single_error_is_visible_as_degraded(self):
        row, _ = timeline_row(
            "d",
            DomainSeries(invocations={"t": 1000.0}, errors={"t": 1.0}),
            ["t"],
        )
        assert row.current is HealthBand.DEGRADED

    def test_a_red_domain_turns_the_platform_row_red(self):
        red, red_bands = timeline_row(
            "a", DomainSeries(invocations={"t": 1000.0}, errors={"t": 6.0}), ["t"]
        )
        _, green_bands = timeline_row(
            "b", DomainSeries(invocations={"t": 1000.0}, errors={"t": 0.0}), ["t"]
        )
        platform = platform_row({"a": red_bands, "b": green_bands}, ["t"])
        assert red.current is HealthBand.ERROR
        assert platform.current is HealthBand.ERROR

    def test_zero_invocations_does_not_divide_by_zero(self):
        """And must not fabricate a 100% failure rate out of an idle bucket."""
        signals = signals_at(DomainSeries(invocations={"t": 0.0}, errors={"t": 0.0}), "t")
        assert signals.error_rate == 0.0

    def test_a_high_rate_produces_an_error_band(self):
        row, _ = timeline_row(
            "d",
            DomainSeries(invocations={"t": 100.0}, errors={"t": 90.0}),
            ["t"],
        )
        assert row.current is HealthBand.ERROR
        assert any(issue["type"] == "error_rate" for issue in row.issues)


class TestErrorCountScaling:
    """The count threshold is per alarm period and scales with bucket width."""

    @pytest.mark.parametrize(
        ("period", "expected"),
        [(300, 5), (60, 1), (3600, 60), (21600, 360)],
    )
    def test_scales_with_the_bucket(self, period, expected):
        assert thresholds_for_period(period).error_count_error == expected

    def test_never_scales_below_one(self):
        assert thresholds_for_period(1).error_count_error == 1

    def test_degraded_is_not_scaled(self):
        assert thresholds_for_period(3600).error_count_degraded == 1

    def test_a_disabled_threshold_stays_disabled(self):
        base = DEFAULT_THRESHOLDS.with_overrides(error_count_error=None)
        assert thresholds_for_period(3600, base).error_count_error is None

    def test_the_reference_period_matches_the_alarm_period(self):
        assert ERROR_COUNT_REFERENCE_PERIOD_SECONDS == 300


class TestDurationUnits:
    """CloudWatch reports Duration in milliseconds; HealthSignals wants seconds."""

    def test_milliseconds_are_converted_to_seconds(self):
        signals = signals_at(
            DomainSeries(invocations={"t": 1.0}, duration_p95_ms={"t": 2500.0}),
            "t",
        )
        assert signals.p95_duration_seconds == pytest.approx(2.5)
        assert MS_PER_SECOND == 1000.0

    def test_an_absent_duration_stays_none_rather_than_zero(self):
        """Zero would read as an impossibly fast p95 and, with a latency threshold
        configured, score as healthy on no evidence."""
        signals = signals_at(DomainSeries(invocations={"t": 1.0}), "t")
        assert signals.p95_duration_seconds is None


class TestSegmentCollapsing:
    """Runs, not cells — 30 days of hour buckets is ~16,000 cells platform-wide."""

    def test_contiguous_same_band_buckets_merge(self):
        segments = collapse_segments(
            [
                ("t1", HealthBand.HEALTHY),
                ("t2", HealthBand.HEALTHY),
                ("t3", HealthBand.HEALTHY),
            ]
        )
        assert segments == (BandSegment(HealthBand.HEALTHY, "t1", "t3", 3),)

    def test_a_band_change_starts_a_new_segment(self):
        segments = collapse_segments(
            [
                ("t1", HealthBand.HEALTHY),
                ("t2", HealthBand.ERROR),
                ("t3", HealthBand.HEALTHY),
            ]
        )
        assert [(s.band, s.buckets) for s in segments] == [
            (HealthBand.HEALTHY, 1),
            (HealthBand.ERROR, 1),
            (HealthBand.HEALTHY, 1),
        ]

    def test_end_is_the_last_buckets_timestamp_not_an_exclusive_bound(self):
        """Inclusive on purpose: an exclusive end would need the period, and would be
        wrong for the final bucket of a window."""
        segments = collapse_segments([("t1", HealthBand.ERROR), ("t2", HealthBand.ERROR)])
        assert segments[0].start == "t1"
        assert segments[0].end == "t2"

    def test_no_buckets_yields_no_segments(self):
        assert collapse_segments([]) == ()

    def test_to_dict_uses_the_wire_vocabulary(self):
        segment = BandSegment(HealthBand.DEGRADED, "a", "b", 2)
        assert segment.to_dict() == {
            "band": "degraded",
            "start": "a",
            "end": "b",
            "buckets": 2,
        }


class TestCurrentIsTheLastReportedBucket:
    """The regression that shipped: CloudWatch publishes 1-3 minutes late, so the
    trailing bucket of every window is empty. Reading `bands[-1]` literally reported
    every domain as `unknown` essentially always."""

    def test_a_trailing_empty_bucket_does_not_erase_a_known_band(self):
        series = DomainSeries(invocations={"t1": 100.0}, errors={"t1": 0.0})
        row, bands = timeline_row("d", series, ["t1", "t2", "t3"])
        assert bands[-1] is HealthBand.UNKNOWN, "the empty bucket is still unknown"
        assert row.current is HealthBand.HEALTHY, "but 'now' is the last real reading"

    def test_issues_come_from_the_last_reported_bucket_too(self):
        """Not the union across the window: a day of accumulated issues is a
        changelog, and the question is what is wrong now."""
        series = DomainSeries(
            invocations={"t1": 100.0, "t2": 100.0},
            errors={"t1": 90.0, "t2": 0.0},
        )
        row, _ = timeline_row("d", series, ["t1", "t2", "t3"])
        assert row.current is HealthBand.HEALTHY
        assert row.issues == ()

    def test_nothing_reported_at_all_stays_unknown(self):
        row, _ = timeline_row("d", DomainSeries(), ["t1", "t2"])
        assert row.current is HealthBand.UNKNOWN
        assert row.issues == ()


class TestPlatformRollup:
    """Worst-rank-wins, but only over subjects that actually reported."""

    AXIS = ["t1", "t2"]

    def test_the_worst_reporting_subject_wins(self):
        row = platform_row(
            {
                "a": [HealthBand.HEALTHY, HealthBand.HEALTHY],
                "b": [HealthBand.HEALTHY, HealthBand.ERROR],
            },
            self.AXIS,
            reported_by_subject={"a": [True, True], "b": [True, True]},
        )
        assert [s.band for s in row.segments] == [HealthBand.HEALTHY, HealthBand.ERROR]
        assert row.current is HealthBand.ERROR

    def test_an_idle_domain_does_not_drag_the_platform_to_unknown(self):
        """On a 22-domain platform something is always quiet. Including idle subjects
        would pin this row to `unknown` permanently and make it useless."""
        row = platform_row(
            {
                "busy": [HealthBand.HEALTHY, HealthBand.HEALTHY],
                "idle": [HealthBand.UNKNOWN, HealthBand.UNKNOWN],
            },
            self.AXIS,
            reported_by_subject={"busy": [True, True], "idle": [False, False]},
        )
        assert row.current is HealthBand.HEALTHY
        assert [s.band for s in row.segments] == [HealthBand.HEALTHY]

    def test_a_bucket_with_no_reporting_subject_is_unknown(self):
        """Matching rollup_subjects' contract for an empty contributing set — a
        platform where nothing reported has told us nothing, which is not green."""
        row = platform_row(
            {"a": [HealthBand.HEALTHY]},
            ["t1"],
            reported_by_subject={"a": [False]},
        )
        assert row.segments[0].band is HealthBand.UNKNOWN

    def test_without_reporting_information_every_band_contributes(self):
        row = platform_row({"a": [HealthBand.DEGRADED]}, ["t1"])
        assert row.current is HealthBand.DEGRADED

    def test_a_shorter_band_list_than_the_axis_is_tolerated(self):
        """Defensive: a subject whose series is shorter than the axis must not raise
        an IndexError and take the whole page down."""
        row = platform_row({"a": [HealthBand.ERROR]}, ["t1", "t2"])
        assert len(row.segments) >= 1

    def test_the_row_is_labelled_for_the_ui(self):
        row = platform_row({}, ["t1"], subject_id="platform")
        assert row.id == "platform"
        assert row.to_dict()["id"] == "platform"


class TestReportedHealthGauge:
    """The reported health gauge — the only channel for a signal CloudWatch does not measure.

    Without it a domain whose sole dependency is a red OpenSearch cluster looks
    exactly like a domain nobody happened to call: idle, and therefore `unknown`.
    """

    BUCKET = "2026-07-28T12:00:00Z"

    @pytest.mark.parametrize("band", list(HealthBand))
    def test_band_from_rank_inverts_the_canonical_rank(self, band):
        assert band_from_rank(BAND_RANK[band]) is band

    @pytest.mark.parametrize("rank", [-1, 4, 99, 2.4, 1.6])
    def test_an_out_of_range_rank_is_unknown_not_healthy(self, rank):
        """A corrupt gauge is an absence of evidence, not good news."""
        resolved = band_from_rank(rank)
        if rank in (2.4, 1.6):
            # Rounding is deliberate: CloudWatch returns floats.
            assert resolved in (HealthBand.DEGRADED, HealthBand.UNKNOWN)
        else:
            assert resolved is HealthBand.UNKNOWN

    def test_a_gauge_alone_makes_the_bucket_reported(self):
        series = DomainSeries(health_rank={self.BUCKET: BAND_RANK[HealthBand.ERROR]})
        assert series.reported_at(self.BUCKET) is True

    def test_a_healthy_gauge_contributes_no_issue(self):
        """It is not evidence against another signal's finding."""
        series = DomainSeries(health_rank={self.BUCKET: BAND_RANK[HealthBand.HEALTHY]})
        assert reported_band_issues(series, self.BUCKET) == ()

    def test_an_absent_gauge_contributes_no_issue(self):
        assert reported_band_issues(DomainSeries(), self.BUCKET) == ()

    def test_a_red_dependency_drives_an_otherwise_idle_domain_to_error(self):
        axis = [self.BUCKET]
        series = DomainSeries(health_rank={self.BUCKET: BAND_RANK[HealthBand.ERROR]})
        row, bands = timeline_row("search", series, axis)
        assert bands == [HealthBand.ERROR]
        assert row.current is HealthBand.ERROR
        assert [issue["type"] for issue in row.issues] == ["reported_dependency"]

    def test_without_the_gauge_the_same_domain_is_unknown(self):
        """The control: this is what the timeline showed before the gauge existed."""
        axis = [self.BUCKET]
        row, bands = timeline_row("search", DomainSeries(), axis)
        assert bands == [HealthBand.UNKNOWN]

    def test_the_gauge_competes_with_metric_signals_worst_wins(self):
        axis = [self.BUCKET]
        series = DomainSeries(
            invocations={self.BUCKET: 100.0},
            errors={self.BUCKET: 0.0},
            dlq_depth={self.BUCKET: 3.0},
            health_rank={self.BUCKET: BAND_RANK[HealthBand.ERROR]},
        )
        row, _ = timeline_row("audit", series, axis)
        assert row.current is HealthBand.ERROR
        # Both reasons are named — the operator needs to know the queue is backed up
        # AND that a dependency is down, not merely which one scored worse.
        types = {issue["type"] for issue in row.issues}
        assert {"dlq_backlog", "reported_dependency"} <= types

    def test_a_degraded_gauge_does_not_mask_a_worse_metric_signal(self):
        axis = [self.BUCKET]
        series = DomainSeries(
            invocations={self.BUCKET: 10.0},
            errors={self.BUCKET: 5.0},  # 50% error rate -> error
            health_rank={self.BUCKET: BAND_RANK[HealthBand.DEGRADED]},
        )
        row, _ = timeline_row("assets", series, axis)
        assert row.current is HealthBand.ERROR

    def test_an_unknown_gauge_ranks_below_a_measured_warning(self):
        """`unknown` outranks healthy but never a known problem (BAND_RANK order)."""
        axis = [self.BUCKET]
        series = DomainSeries(
            invocations={self.BUCKET: 10.0},
            dlq_depth={self.BUCKET: 1.0},
            health_rank={self.BUCKET: BAND_RANK[HealthBand.UNKNOWN]},
        )
        row, _ = timeline_row("assets", series, axis)
        assert row.current is HealthBand.DEGRADED

    def test_a_gauge_reported_domain_contributes_to_the_platform_rollup(self):
        axis = [self.BUCKET]
        series = DomainSeries(health_rank={self.BUCKET: BAND_RANK[HealthBand.ERROR]})
        _, bands = timeline_row("search", series, axis)
        row = platform_row(
            {"search": bands},
            axis,
            reported_by_subject={"search": [series.reported_at(self.BUCKET)]},
        )
        assert row.current is HealthBand.ERROR
