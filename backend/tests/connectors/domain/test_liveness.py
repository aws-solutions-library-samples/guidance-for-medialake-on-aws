"""Scheduled connector-liveness signals (pure)."""

from datetime import UTC, datetime

from connectors.domain.liveness import (
    build_backlog_metric_datum,
    evaluate_config_verification,
    latest_ingest_iso,
)


class TestConfigVerification:
    def test_all_present_passes(self):
        result = evaluate_config_verification(
            rule_enabled=True, notification_configured=True, access_ok=True
        )
        assert result.failed is False
        assert result.reasons == []

    def test_disabled_rule_fails_with_reason(self):
        result = evaluate_config_verification(
            rule_enabled=False, notification_configured=True, access_ok=True
        )
        assert result.failed is True
        assert any("rule" in r.lower() for r in result.reasons)

    def test_multiple_failures_accumulate_reasons(self):
        result = evaluate_config_verification(
            rule_enabled=False, notification_configured=False, access_ok=False
        )
        assert result.failed is True
        assert len(result.reasons) == 3


class TestLatestIngestIso:
    def test_picks_most_recent_positive_datapoint(self):
        points = [
            {"Timestamp": datetime(2026, 7, 8, 9, 0, tzinfo=UTC), "Sum": 3.0},
            {"Timestamp": datetime(2026, 7, 8, 11, 0, tzinfo=UTC), "Sum": 1.0},
            {"Timestamp": datetime(2026, 7, 8, 10, 0, tzinfo=UTC), "Sum": 5.0},
        ]
        assert latest_ingest_iso(points).startswith("2026-07-08T11:00")

    def test_ignores_zero_sum_datapoints(self):
        points = [
            {"Timestamp": datetime(2026, 7, 8, 11, 0, tzinfo=UTC), "Sum": 0.0},
            {"Timestamp": datetime(2026, 7, 8, 9, 0, tzinfo=UTC), "Sum": 2.0},
        ]
        assert latest_ingest_iso(points).startswith("2026-07-08T09:00")

    def test_empty_window_returns_none(self):
        assert latest_ingest_iso([]) is None
        assert latest_ingest_iso([{"Timestamp": datetime.now(UTC), "Sum": 0.0}]) is None

    def test_parses_string_timestamps(self):
        points = [{"Timestamp": "2026-07-08T12:00:00Z", "Sum": 1.0}]
        assert latest_ingest_iso(points).startswith("2026-07-08T12:00")


class TestBacklogMetricDatum:
    def test_builds_gauge_with_connector_dimension(self):
        now = datetime(2026, 7, 8, 12, 0, tzinfo=UTC)
        datum = build_backlog_metric_datum("conn-1", 7, now=now)
        assert datum["MetricName"] == "HumanReviewBacklog"
        assert datum["Dimensions"] == [{"Name": "ConnectorId", "Value": "conn-1"}]
        assert datum["Value"] == 7
        assert datum["Unit"] == "Count"
        assert datum["Timestamp"] == now

    def test_negative_count_clamped_to_zero(self):
        assert build_backlog_metric_datum("c", -5)["Value"] == 0
