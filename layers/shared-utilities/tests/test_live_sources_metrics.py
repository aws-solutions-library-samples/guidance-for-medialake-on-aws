"""The live-source metric set: names, bounded dimensions, and EMF shape."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from shared_utilities.live_sources import metrics as m


class Lines:
    def __init__(self) -> None:
        self.docs: list[dict] = []

    def __call__(self, line: str) -> None:
        self.docs.append(json.loads(line))


def _metrics(lines: Lines, **kwargs) -> m.LiveSourceMetrics:
    return m.LiveSourceMetrics("c-1", write=lines, clock=lambda: 1_700_000_000.5, **kwargs)


def _directive(doc: dict) -> dict:
    (directive,) = doc["_aws"]["CloudWatchMetrics"]
    return directive


def test_an_observation_is_counted_by_outcome_and_timed_on_the_connector_alone():
    lines = Lines()
    _metrics(lines, namespace="MediaLake/Connectors").observation(
        ok=True, duration_ms=588.44, head_lag_seconds=4.7
    )
    count, timing = lines.docs
    assert _directive(count) == {
        "Namespace": "MediaLake/Connectors",
        "Dimensions": [["ConnectorId", "Outcome"]],
        "Metrics": [{"Name": "SourceObservations", "Unit": "Count"}],
    }
    assert (count["ConnectorId"], count["Outcome"], count["SourceObservations"]) == ("c-1", "ok", 1)
    assert count["_aws"]["Timestamp"] == 1_700_000_000_500
    assert _directive(timing)["Dimensions"] == [["ConnectorId"]]
    assert timing["ObserveDurationMs"] == 588.4
    assert timing["SourceHeadLagSeconds"] == 4.7


def test_a_failed_observation_reports_no_lag():
    lines = Lines()
    _metrics(lines).observation(ok=False, duration_ms=10, head_lag_seconds=4.7)
    count, timing = lines.docs
    assert count["Outcome"] == "failed"
    assert "SourceHeadLagSeconds" not in timing


def test_the_namespace_comes_from_the_worker_environment(monkeypatch):
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "Custom/Ns")
    lines = Lines()
    _metrics(lines).tick(failed=0)
    assert _directive(lines.docs[0])["Namespace"] == "Custom/Ns"
    monkeypatch.delenv("POWERTOOLS_METRICS_NAMESPACE")
    _metrics(lines).tick(failed=0)
    assert _directive(lines.docs[1])["Namespace"] == "MediaLake/Connectors"


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("STORE_AUTH_FAILED", "auth"),
        ("STORE_UNAVAILABLE", "unavailable"),
        ("STORE_NOT_FOUND", "not_found"),
        ("SOURCE_NOT_FOUND", "not_found"),
        ("STORE_RESPONSE_INVALID", "invalid"),
    ],
)
def test_store_errors_are_counted_by_kind(code, kind):
    lines = Lines()
    _metrics(lines).store_error(code)
    (doc,) = lines.docs
    assert _directive(doc)["Dimensions"] == [["ConnectorId", "Kind"]]
    assert (doc["Kind"], doc["StoreErrors"]) == (kind, 1)


@pytest.mark.parametrize("code", ["WAITING_FOR_TAMS_MEDIA", "INTEGRATION_UNAVAILABLE", None, ""])
def test_a_failure_that_is_not_the_stores_is_not_a_store_error(code):
    lines = Lines()
    _metrics(lines).store_error(code)
    assert lines.docs == []


def test_range_reads_derived_assets_windows_and_ticks():
    lines = Lines()
    metrics = _metrics(lines)
    metrics.read_range(ok=False, duration_ms=1200)
    metrics.derived_assets(0)
    metrics.derived_assets(2)
    metrics.windows_announced(0)
    metrics.windows_announced(3)
    metrics.tick(failed=1)
    reads, read_time, derived, windows, tick = lines.docs
    assert (reads["ReadRangeRequests"], reads["Outcome"]) == (1, "failed")
    assert read_time["ReadRangeDurationMs"] == 1200
    assert derived["DerivedAssetsRegistered"] == 2
    assert windows["AnalysisWindowsAnnounced"] == 3
    assert (tick["Ticks"], tick["TickFanoutFailures"]) == (1, 1)


def test_the_cut_store_metrics():
    lines = Lines()
    metrics = _metrics(lines)
    metrics.cuts_written(0)
    metrics.cuts_written(1)
    metrics.cut_segments_registered(0)
    metrics.cut_segments_registered(12)
    metrics.cut_write_failure("forbidden")
    metrics.cut_write_failure("something-else")
    metrics.cuts_deleted()
    metrics.cut_gap_seconds(0)
    metrics.cut_gap_seconds(6.5)
    written, segments, forbidden, other, deleted, gap = lines.docs
    assert written["CutsWritten"] == 1
    assert segments["CutSegmentsRegistered"] == 12
    assert (forbidden["CutWriteFailures"], forbidden["Kind"]) == (1, "forbidden")
    # An unknown kind is still counted, as internal: the dimension stays bounded.
    assert other["Kind"] == "internal"
    assert deleted["CutsDeleted"] == 1
    assert gap["CutGapSeconds"] == 6.5
    assert forbidden["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["ConnectorId", "Kind"]]


def test_a_cut_failure_kind_is_not_a_store_error_kind():
    metrics = _metrics(Lines())
    with pytest.raises(ValueError):
        metrics.document({"StoreErrors": (1, "Count")}, Kind="forbidden")


def test_only_bounded_dimensions_are_accepted():
    metrics = _metrics(Lines())
    with pytest.raises(ValueError):
        metrics.document({"X": (1, "Count")}, Outcome="maybe")
    with pytest.raises(ValueError):
        metrics.document({"X": (1, "Count")}, SourceRef="abc")


def test_a_write_failure_never_reaches_the_worker():
    def broken(_line: str) -> None:
        raise OSError("stdout closed")

    m.LiveSourceMetrics("c-1", write=broken).observation(ok=True, duration_ms=1)


def test_head_lag_reads_the_declared_clock():
    now = datetime(2026, 11, 4, 20, 36, 34, tzinfo=UTC)
    head_utc = int((now.timestamp() - 4.7) * 1e9)
    assert m.head_lag_seconds(str(head_utc), clock={"kind": "epoch_utc"}, now=now) == pytest.approx(
        4.7, abs=0.01
    )
    # The same number read as TAI is 37 s further behind.
    assert m.head_lag_seconds(head_utc, clock={"kind": "epoch_tai"}, now=now) == pytest.approx(
        41.7, abs=0.01
    )
    assert m.head_lag_seconds(head_utc, clock={"kind": "unknown"}, now=now) is None
    assert m.head_lag_seconds(head_utc, clock=None, now=now) is None
    assert m.head_lag_seconds("not-a-number", clock={"kind": "epoch_utc"}, now=now) is None


def test_store_age_is_measured_from_the_stores_segments_updated():
    now = datetime(2026, 11, 4, 20, 36, 34, tzinfo=UTC)
    assert m.store_age_seconds("2026-11-04T20:36:29Z", now=now) == 5.0
    assert m.store_age_seconds("2026-11-04T20:36:29+00:00", now=now) == 5.0
    assert m.store_age_seconds("2026-11-04T20:36:29", now=now) == 5.0
    assert m.store_age_seconds(None, now=now) is None
    assert m.store_age_seconds("yesterday", now=now) is None


# -- webhook-triggered ingest -------------------------------------------------------


def test_the_ingress_metrics():
    lines = Lines()
    metrics = _metrics(lines, namespace="MediaLake/Connectors")
    for outcome in ("accepted", "rejected", "failed"):
        metrics.webhook_delivery(outcome)
    metrics.webhook_verify_failure()
    *deliveries, verify = lines.docs
    assert [(d["WebhookDeliveries"], d["Outcome"]) for d in deliveries] == [
        (1, "accepted"),
        (1, "rejected"),
        (1, "failed"),
    ]
    assert _directive(deliveries[0])["Dimensions"] == [["ConnectorId", "Outcome"]]
    assert _directive(verify)["Dimensions"] == [["ConnectorId"]]
    assert verify["WebhookVerifyFailures"] == 1


@pytest.mark.parametrize(
    "kind",
    [
        "segments_added",
        "segments_deleted",
        "flow",
        "source",
        "sweep",
        "check",
        "rotate",
        "unmatched",
    ],
)
def test_notifications_are_counted_by_kind(kind):
    lines = Lines()
    _metrics(lines).webhook_notification(kind)
    (doc,) = lines.docs
    assert _directive(doc)["Dimensions"] == [["ConnectorId", "Kind"]]
    assert (doc["WebhookNotifications"], doc["Kind"]) == (1, kind)


@pytest.mark.parametrize("reason", ["covered", "spacing", "poll_mode"])
def test_skipped_hints_are_counted_by_reason(reason):
    lines = Lines()
    metrics = _metrics(lines)
    metrics.notifications_skipped(reason, 0)
    metrics.notifications_skipped(reason, 3)
    (doc,) = lines.docs
    assert _directive(doc)["Dimensions"] == [["ConnectorId", "Reason"]]
    assert (doc["WebhookNotificationsSkipped"], doc["Reason"]) == (3, reason)


def test_store_requests_are_counted_by_mode():
    lines = Lines()
    metrics = _metrics(lines)
    metrics.store_requests("webhook", 0)
    metrics.store_requests("poll", 7)
    metrics.store_requests("webhook", 2)
    poll, webhook = lines.docs
    assert (poll["TamsStoreRequests"], poll["Mode"]) == (7, "poll")
    assert (webhook["TamsStoreRequests"], webhook["Mode"]) == (2, "webhook")
    assert _directive(poll)["Dimensions"] == [["ConnectorId", "Mode"]]


def test_webhook_lag_is_clamped():
    lines = Lines()
    metrics = _metrics(lines)
    metrics.webhook_lag(1.2345)
    metrics.webhook_lag(-5)
    metrics.webhook_lag(200_000)
    assert [doc["WebhookLagSeconds"] for doc in lines.docs] == [1.234, 0.0, 86_400]
    assert _directive(lines.docs[0])["Metrics"] == [
        {"Name": "WebhookLagSeconds", "Unit": "Seconds"}
    ]


@pytest.mark.parametrize("kind", ["missing", "error", "disabled", "drift", "unconfigured"])
def test_repairs_are_counted_by_kind(kind):
    lines = Lines()
    _metrics(lines).webhook_repair(kind)
    (doc,) = lines.docs
    assert (doc["WebhookStatusRepairs"], doc["Kind"]) == (1, kind)


def test_checks_and_rotations():
    lines = Lines()
    metrics = _metrics(lines)
    metrics.webhook_check(ok=True)
    metrics.webhook_check(ok=False)
    metrics.webhook_rotation()
    ok, failed, rotation = lines.docs
    assert (ok["WebhookChecks"], ok["Outcome"]) == (1, "ok")
    assert failed["Outcome"] == "failed"
    assert rotation["WebhookRotations"] == 1
    assert _directive(rotation)["Dimensions"] == [["ConnectorId"]]


@pytest.mark.parametrize(
    "emit",
    [
        lambda metrics: metrics.webhook_delivery("ok"),
        lambda metrics: metrics.webhook_notification("flows/segments_added"),
        lambda metrics: metrics.notifications_skipped("late"),
        lambda metrics: metrics.store_requests("push", 1),
        lambda metrics: metrics.webhook_repair("auth"),
    ],
)
def test_an_unbounded_webhook_value_is_never_written(emit):
    lines = Lines()
    emit(_metrics(lines))
    assert lines.docs == []


def test_each_dimension_belongs_to_its_metric():
    metrics = _metrics(Lines())
    # A delivery outcome is not an observation outcome, and a repair kind is not a
    # notification kind: each metric's values are its own.
    with pytest.raises(ValueError):
        metrics.document({"SourceObservations": (1, "Count")}, Outcome="accepted")
    with pytest.raises(ValueError):
        metrics.document({"WebhookNotifications": (1, "Count")}, Kind="drift")
    with pytest.raises(ValueError):
        metrics.document({"WebhookRotations": (1, "Count")}, Kind="missing")
    with pytest.raises(ValueError):
        metrics.document({"TamsStoreRequests": (1, "Count")}, Reason="covered")
