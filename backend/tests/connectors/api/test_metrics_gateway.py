"""Unit tests for the connector CloudWatch MetricsGateway.

Covers query construction (queue/function dimensions), window/period mapping,
the two-tier DLQ combine, sum-vs-max aggregation across connectors, and graceful
degradation when GetMetricData fails.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import ClientError

from connectors.api.metrics_gateway import (
    DEFAULT_PERIOD,
    LIVE_SOURCE_METRICS,
    LOGICAL_METRICS,
    METRIC_PUBLISH_DELAY_SECONDS,
    WINDOW_SECONDS,
    MetricsGateway,
    _queue_name_from_url,
    failure_metrics_for,
)

T1 = datetime(2026, 6, 26, 12, 0, tzinfo=UTC)
T2 = datetime(2026, 6, 26, 12, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _pin_resource_naming(monkeypatch):
    """Pin RESOURCE_PREFIX/ENVIRONMENT so the reconstructed ingest function name
    resolves deterministically to <prefix>-<env>-connector-*."""
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")


@pytest.fixture(autouse=True)
def _clear_metrics_cache():
    """The bounded-TTL cache is class-level; reset it around every test for isolation."""
    MetricsGateway.clear_cache()
    yield
    MetricsGateway.clear_cache()


def _connector(cid: str = "abcd1234efgh", name: str = "Prod") -> dict[str, Any]:
    short = cid[:8]
    base = "https://sqs.us-east-1.amazonaws.com/111122223333"
    return {
        "connector_id": cid,
        "name": name,
        "sqs_queue_url": f"{base}/ml-dev-connector-{short}-ingestion",
        "dlq_tier1_url": f"{base}/ml-dev-connector-{short}-dlq",
        "dlq_tier2_url": f"{base}/ml-dev-connector-{short}-lambda-dlq",
    }


class _FakeCloudWatch:
    """Returns canned MetricDataResults keyed by query Id; records calls."""

    def __init__(self, results: dict[str, tuple[list, list]] | None = None) -> None:
        self._results = results or {}
        self.calls: list[dict[str, Any]] = []

    def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        out = []
        for query in kwargs["MetricDataQueries"]:
            qid = query["Id"]
            timestamps, values = self._results.get(qid, ([], []))
            out.append({"Id": qid, "Timestamps": list(timestamps), "Values": list(values)})
        return {"MetricDataResults": out}


class _RaisingCloudWatch:
    def __init__(self) -> None:
        self.calls = 0

    def get_metric_data(self, **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "GetMetricData")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_queue_name_from_url() -> None:
    assert (
        _queue_name_from_url(
            "https://sqs.us-east-1.amazonaws.com/111/ml-dev-connector-abcd1234-dlq"
        )
        == "ml-dev-connector-abcd1234-dlq"
    )
    assert _queue_name_from_url(None) is None
    assert _queue_name_from_url("") is None


# ---------------------------------------------------------------------------
# Query construction
# ---------------------------------------------------------------------------


def test_query_construction_targets_correct_dimensions() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    gateway.get_connector_metrics(_connector(), window="24h")

    queries = {q["Id"]: q for q in cw.calls[0]["MetricDataQueries"]}

    backlog = queries["c0_backlog"]["MetricStat"]
    assert backlog["Metric"]["Namespace"] == "AWS/SQS"
    assert backlog["Metric"]["MetricName"] == "ApproximateNumberOfMessagesVisible"
    assert backlog["Metric"]["Dimensions"] == [
        {"Name": "QueueName", "Value": "ml-dev-connector-abcd1234-ingestion"}
    ]

    # Lambda function name is derived from connector_id[:8].
    inv = queries["c0_inv"]["MetricStat"]
    assert inv["Metric"]["Namespace"] == "AWS/Lambda"
    assert inv["Metric"]["Dimensions"] == [
        {"Name": "FunctionName", "Value": "ml-dev-connector-abcd1234-ingest"}
    ]


def test_window_and_period_mapping() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    result = gateway.get_connector_metrics(_connector(), window="1h")
    assert result["window"] == "1h"
    assert result["period"] == DEFAULT_PERIOD["1h"]
    # Every query uses the resolved period.
    assert all(
        q["MetricStat"]["Period"] == DEFAULT_PERIOD["1h"] for q in cw.calls[0]["MetricDataQueries"]
    )

    # Explicit period override wins.
    cw2 = _FakeCloudWatch()
    gateway2 = MetricsGateway(cloudwatch_client=cw2)
    result2 = gateway2.get_connector_metrics(_connector(), window="1h", period=120)
    assert result2["period"] == 120
    assert all(q["MetricStat"]["Period"] == 120 for q in cw2.calls[0]["MetricDataQueries"])


def test_unknown_window_falls_back_to_default() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)
    # An unknown label still resolves to a sane lookback (default window seconds).
    result = gateway.get_connector_metrics(_connector(), window="bogus")
    start = datetime.fromisoformat(result["startTime"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(result["endTime"].replace("Z", "+00:00"))
    assert int((end - start).total_seconds()) == WINDOW_SECONDS["24h"]


def test_window_end_is_clamped_to_a_complete_period() -> None:
    # CloudWatch SQS metrics lag wall-clock by minutes; querying to `now`
    # returned empty trailing periods that charted as a false cliff. The end
    # must sit at least the publish-delay allowance behind now AND on a period
    # boundary (a partial Sum bucket under-reports and reads as a dip).
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)
    before = datetime.now(UTC)
    result = gateway.get_connector_metrics(_connector(), window="1h")
    end = datetime.fromisoformat(result["endTime"].replace("Z", "+00:00"))
    period = result["period"]
    assert (before - end).total_seconds() >= METRIC_PUBLISH_DELAY_SECONDS - 1
    assert int(end.timestamp()) % period == 0
    # The span is still exactly one window wide (clamp shifts, never shrinks).
    start = datetime.fromisoformat(result["startTime"].replace("Z", "+00:00"))
    assert int((end - start).total_seconds()) == WINDOW_SECONDS["1h"]


# ---------------------------------------------------------------------------
# Series assembly
# ---------------------------------------------------------------------------


def test_all_logical_metrics_present() -> None:
    gateway = MetricsGateway(cloudwatch_client=_FakeCloudWatch())
    result = gateway.get_connector_metrics(_connector(), window="24h")
    metrics_returned = {s["metric"] for s in result["series"]}
    assert metrics_returned == {m["key"] for m in LOGICAL_METRICS}


def test_dlq_depth_combines_both_tiers() -> None:
    cw = _FakeCloudWatch(
        {
            "c0_dlq1": ([T1, T2], [2.0, 3.0]),
            "c0_dlq2": ([T1, T2], [5.0, 1.0]),
        }
    )
    gateway = MetricsGateway(cloudwatch_client=cw)
    result = gateway.get_connector_metrics(_connector(), window="24h")

    dlq = next(s for s in result["series"] if s["metric"] == "dlqDepth")
    values = [p["v"] for p in dlq["datapoints"]]
    assert values == [7.0, 4.0]  # tier1 + tier2 at each timestamp


# ---------------------------------------------------------------------------
# Aggregation across connectors
# ---------------------------------------------------------------------------


def test_aggregate_sums_counts_and_maxes_age() -> None:
    cw = _FakeCloudWatch(
        {
            # backlog (sum) at the same timestamp across two connectors
            "c0_backlog": ([T1], [10.0]),
            "c1_backlog": ([T1], [20.0]),
            # oldest-message-age (max), not sum
            "c0_age": ([T1], [100.0]),
            "c1_age": ([T1], [300.0]),
        }
    )
    gateway = MetricsGateway(cloudwatch_client=cw)

    result = gateway.get_aggregate_metrics(
        [_connector("aaaa1111", "A"), _connector("bbbb2222", "B")], window="24h"
    )

    backlog = next(s for s in result["series"] if s["metric"] == "queueBacklog")
    assert backlog["datapoints"][0]["v"] == 30.0  # 10 + 20

    age = next(s for s in result["series"] if s["metric"] == "oldestMessageAge")
    assert age["datapoints"][0]["v"] == 300.0  # max(100, 300)

    # Per-connector breakdown is included for the sparklines.
    assert [c["connectorId"] for c in result["connectors"]] == ["aaaa1111", "bbbb2222"]
    assert result["connectors"][0]["connectorName"] == "A"


def test_aggregate_empty_connectors_makes_no_calls() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)
    result = gateway.get_aggregate_metrics([], window="24h")
    assert cw.calls == []
    assert result["connectors"] == []
    # Aggregate series still present (just empty datapoints).
    assert {s["metric"] for s in result["series"]} == {m["key"] for m in LOGICAL_METRICS}


# ---------------------------------------------------------------------------
# Resilience
# ---------------------------------------------------------------------------


def test_graceful_degradation_on_client_error() -> None:
    cw = _RaisingCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    # Should not raise; returns empty series instead of a 500.
    result = gateway.get_connector_metrics(_connector(), window="24h")
    assert cw.calls == 1
    assert all(s["datapoints"] == [] for s in result["series"])


# ---------------------------------------------------------------------------
# Realtime error rate — origin-tagged custom metrics
# ---------------------------------------------------------------------------


def test_realtime_error_rate_from_custom_metrics() -> None:
    cw = _FakeCloudWatch({"errs": ([T1], [5.0]), "ok": ([T1], [95.0])})
    gateway = MetricsGateway(cloudwatch_client=cw)

    rate = gateway.get_realtime_error_rate("abcd1234efgh")

    assert rate == 0.05
    # Reads the custom namespace with a realtime origin (not native AWS/Lambda), through
    # SEARCH: the worker's dimension set also carries TenantId and service, so a fixed
    # {ConnectorId, Origin} MetricStat matched nothing.
    expression = cw.calls[0]["MetricDataQueries"][0]["Expression"]
    assert expression.startswith("SUM(SEARCH('")
    assert 'Namespace="MediaLake/Connectors"' in expression
    assert 'MetricName="ProcessingErrors"' in expression
    assert 'ConnectorId="abcd1234efgh"' in expression
    assert 'Origin="realtime"' in expression


def test_realtime_error_rate_zero_when_no_traffic() -> None:
    cw = _FakeCloudWatch({})  # no datapoints
    gateway = MetricsGateway(cloudwatch_client=cw)
    assert gateway.get_realtime_error_rate("abcd1234efgh") == 0.0


def test_realtime_error_rate_degrades_gracefully_on_cloudwatch_error() -> None:
    gateway = MetricsGateway(cloudwatch_client=_RaisingCloudWatch())
    assert gateway.get_realtime_error_rate("abcd1234efgh") == 0.0


def test_realtime_error_rate_empty_connector_id_is_zero() -> None:
    gateway = MetricsGateway(cloudwatch_client=_FakeCloudWatch())
    assert gateway.get_realtime_error_rate("") == 0.0


# ---------------------------------------------------------------------------
# Bounded-TTL cache
# ---------------------------------------------------------------------------


def test_connector_metrics_are_cached_within_ttl() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    gateway.get_connector_metrics(_connector(), window="24h")
    calls_after_first = len(cw.calls)
    gateway.get_connector_metrics(_connector(), window="24h")

    # Second identical read is served from cache — CloudWatch is not queried again.
    assert len(cw.calls) == calls_after_first

    MetricsGateway.clear_cache()
    gateway.get_connector_metrics(_connector(), window="24h")
    assert len(cw.calls) > calls_after_first


def test_different_window_is_not_a_cache_hit() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    gateway.get_connector_metrics(_connector(), window="1h")
    first = len(cw.calls)
    gateway.get_connector_metrics(_connector(), window="24h")
    assert len(cw.calls) > first


# ---------------------------------------------------------------------------
# Tier-1 DLQ age on the windowed series
# ---------------------------------------------------------------------------


def test_tier1_dlq_oldest_age_is_charted_on_the_window() -> None:
    cw = _FakeCloudWatch({"c0_dlq1age": ([T1, T2], [120.0, 300.0])})
    gateway = MetricsGateway(cloudwatch_client=cw)

    result = gateway.get_connector_metrics(_connector(), window="24h")

    dlq_age = next(s for s in result["series"] if s["metric"] == "dlqOldestAge")
    assert dlq_age["unit"] == "Seconds"
    assert [p["v"] for p in dlq_age["datapoints"]] == [120.0, 300.0]
    # The age query targets the Tier-1 DLQ's ApproximateAgeOfOldestMessage on the same window.
    age_query = next(q for q in cw.calls[0]["MetricDataQueries"] if q["Id"] == "c0_dlq1age")
    assert age_query["MetricStat"]["Metric"]["MetricName"] == "ApproximateAgeOfOldestMessage"


# ---------------------------------------------------------------------------
# Window->period mapping + measured-0 vs empty series (verify/lock)
# ---------------------------------------------------------------------------


def test_window_period_mapping_matches_fr() -> None:
    # FR/6.3 provisional mapping: 1h->60s, 6h & 24h->300s, 7d->3600s, 30d->21600s.
    assert DEFAULT_PERIOD == {
        "1h": 60,
        "6h": 300,
        "24h": 300,
        "7d": 3600,
        "30d": 21600,
    }


def test_measured_zero_is_preserved_and_empty_series_is_not_coalesced() -> None:
    # A measured 0 is a real datapoint; a metric with NO data yields an empty series
    # (never coalesced to 0), so the UI can show a truthful 0 vs a no-data card.
    cw = _FakeCloudWatch({"c0_backlog": ([T1, T2], [0.0, 0.0])})  # 'received' has no data
    gateway = MetricsGateway(cloudwatch_client=cw)

    result = gateway.get_connector_metrics(_connector(), window="24h")

    backlog = next(s for s in result["series"] if s["metric"] == "queueBacklog")
    assert [p["v"] for p in backlog["datapoints"]] == [0.0, 0.0]  # measured zeros preserved
    received = next(s for s in result["series"] if s["metric"] == "messagesReceived")
    assert received["datapoints"] == []  # empty series, not [0]


# ---------------------------------------------------------------------------
# What applies to a connector: a poll connector has no queue (A1)
# ---------------------------------------------------------------------------


def _poll_connector(cid: str = "87fd5f29-cfd6-4f5d-b295-c5bab86f6d17") -> dict[str, Any]:
    """A poll connector's record: its worker is ``…-poll`` and it has no queue or DLQ."""
    return {
        "connector_id": cid,
        "name": "Store",
        "lambda_function_name": f"ml-dev-connector-{cid[:8]}-poll",
    }


def test_a_poll_connector_reads_its_poll_worker_and_no_queue() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)

    result = gateway.get_connector_metrics(_poll_connector(), capabilities=("poll", "sources"))

    queries = cw.calls[0]["MetricDataQueries"]
    stats = [q["MetricStat"]["Metric"] for q in queries if "MetricStat" in q]
    assert all(metric["Namespace"] != "AWS/SQS" for metric in stats)
    functions = {
        d["Value"] for metric in stats for d in metric["Dimensions"] if d["Name"] == "FunctionName"
    }
    assert functions == {"ml-dev-connector-87fd5f29-poll"}
    # Only the series that exist, never a queue series reading a measured-looking zero:
    # the worker's, then the live-source set its version's capability gives it.
    assert [s["metric"] for s in result["series"]] == [
        "invocations",
        "errors",
        *(m["key"] for m in LIVE_SOURCE_METRICS if "capability" not in m),
    ]


def test_a_sources_connector_charts_its_observations_and_reads_not_lambda() -> None:
    result = MetricsGateway(cloudwatch_client=_FakeCloudWatch()).get_connector_metrics(
        _poll_connector(), capabilities=("poll", "sources")
    )
    charted = {s["metric"] for s in result["series"] if s["overview"]}
    assert charted == {"observations", "observationsFailed", "rangeReads", "rangeReadsFailed"}


def test_the_live_source_series_read_what_the_worker_emits() -> None:
    cid = "87fd5f29-0000-4000-8000-000000000000"
    cw = _FakeCloudWatch(
        {
            "c0_observations": ([T1, T2], [4.0, 5.0]),
            "c0_observationsfailed": ([T2], [1.0]),
            "c0_headlag": ([T1], [41.7]),
            "c0_storeerrors": ([T2], [2.0]),
        }
    )
    result = MetricsGateway(cloudwatch_client=cw).get_connector_metrics(
        _poll_connector(cid), capabilities=("poll", "sources")
    )
    by_id = {q["Id"]: q for q in cw.calls[0]["MetricDataQueries"]}
    ok = by_id["c0_observations"]["MetricStat"]
    assert ok["Metric"] == {
        "Namespace": "MediaLake/Connectors",
        "MetricName": "SourceObservations",
        "Dimensions": [
            {"Name": "ConnectorId", "Value": cid},
            {"Name": "Outcome", "Value": "ok"},
        ],
    }
    assert ok["Stat"] == "Sum"
    assert by_id["c0_headlag"]["MetricStat"]["Stat"] == "Maximum"
    assert by_id["c0_headlag"]["MetricStat"]["Metric"]["Dimensions"] == [
        {"Name": "ConnectorId", "Value": cid}
    ]
    assert by_id["c0_observedurationp95"]["MetricStat"]["Stat"] == "p95"
    # Every Kind of store failure, summed.
    assert 'MetricName="StoreErrors"' in by_id["c0_storeerrors"]["Expression"]
    assert f'ConnectorId="{cid}"' in by_id["c0_storeerrors"]["Expression"]
    series = {s["metric"]: s for s in result["series"]}
    assert [p["v"] for p in series["observations"]["datapoints"]] == [4.0, 5.0]
    assert [p["v"] for p in series["observationsFailed"]["datapoints"]] == [1.0]
    assert series["headLag"]["unit"] == "Seconds"
    assert [p["v"] for p in series["storeErrors"]["datapoints"]] == [2.0]
    assert series["derivedAssets"]["datapoints"] == []  # nothing reported is no data
    # Without create_derived_asset_sources, no store-copy series.
    assert not {"cutsWritten", "cutWriteFailures", "cutsDeleted"} & set(series)


def test_a_connector_creating_derived_asset_sources_gets_the_copy_series() -> None:
    cid = "87fd5f29-0000-4000-8000-000000000001"
    cw = _FakeCloudWatch(
        {
            "c0_cutswritten": ([T1], [1.0]),
            "c0_cutsegments": ([T1, T2], [10.0, 12.0]),
            "c0_cutwritefailures": ([T2], [3.0]),
        }
    )
    result = MetricsGateway(cloudwatch_client=cw).get_connector_metrics(
        _poll_connector(cid),
        capabilities=("poll", "sources", "create_derived_asset_sources"),
    )
    by_id = {q["Id"]: q for q in cw.calls[0]["MetricDataQueries"]}
    assert by_id["c0_cutswritten"]["MetricStat"]["Metric"]["MetricName"] == "CutsWritten"
    assert by_id["c0_cutsdeleted"]["MetricStat"]["Metric"]["MetricName"] == "CutsDeleted"
    assert by_id["c0_cutgapseconds"]["MetricStat"]["Metric"]["MetricName"] == "CutGapSeconds"
    # Every Kind of write failure, summed.
    assert 'MetricName="CutWriteFailures"' in by_id["c0_cutwritefailures"]["Expression"]
    series = {s["metric"]: s for s in result["series"]}
    assert [p["v"] for p in series["cutSegments"]["datapoints"]] == [10.0, 12.0]
    assert [p["v"] for p in series["cutWriteFailures"]["datapoints"]] == [3.0]
    assert series["cutsDeleted"]["datapoints"] == []
    assert not any(series[key]["overview"] for key in ("cutsWritten", "cutWriteFailures"))


def test_a_connector_without_sources_gets_no_live_source_queries() -> None:
    cw = _FakeCloudWatch()
    MetricsGateway(cloudwatch_client=cw).get_connector_metrics(
        _connector(), capabilities=("browse",)
    )
    assert all("Expression" not in q for q in cw.calls[0]["MetricDataQueries"])
    names = {q["MetricStat"]["Metric"]["Namespace"] for q in cw.calls[0]["MetricDataQueries"]}
    assert names == {"AWS/SQS", "AWS/Lambda"}


def test_a_queue_fed_connector_charts_arrivals_drains_and_its_worker() -> None:
    result = MetricsGateway(cloudwatch_client=_FakeCloudWatch()).get_connector_metrics(
        _connector(), capabilities=("browse", "sync")
    )
    charted = {s["metric"] for s in result["series"] if s["overview"]}
    assert charted == {"messagesSent", "messagesReceived", "invocations", "errors"}


def test_the_stored_function_name_wins_over_the_ingest_name() -> None:
    gateway = MetricsGateway(cloudwatch_client=_FakeCloudWatch())
    assert gateway.function_name(_poll_connector()) == "ml-dev-connector-87fd5f29-poll"
    assert gateway.function_name({"connector_id": "abcd1234efgh"}) == (
        "ml-dev-connector-abcd1234-ingest"
    )


def test_an_aggregate_breakdown_carries_each_connectors_own_series() -> None:
    poll = _poll_connector()
    result = MetricsGateway(cloudwatch_client=_FakeCloudWatch()).get_aggregate_metrics(
        [_connector(), poll], capabilities={poll["connector_id"]: ("poll", "sources")}
    )
    s3_row, poll_row = result["connectors"]
    assert len(s3_row["series"]) == len(LOGICAL_METRICS)
    assert [s["metric"] for s in poll_row["series"]][:2] == ["invocations", "errors"]
    assert {s["metric"] for s in poll_row["series"]} >= {"observations", "headLag"}
    # The fleet aggregate has every resource series, and the live-source ones because a
    # connector in the fleet has them; no store-copy series, because none creates
    # derived asset sources.
    assert {s["metric"] for s in result["series"]} == {
        m["key"] for m in (*LOGICAL_METRICS, *LIVE_SOURCE_METRICS) if "capability" not in m
    }


def test_a_fleet_without_sources_aggregates_no_live_source_series() -> None:
    result = MetricsGateway(cloudwatch_client=_FakeCloudWatch()).get_aggregate_metrics(
        [_connector()]
    )
    assert {s["metric"] for s in result["series"]} == {m["key"] for m in LOGICAL_METRICS}


# ---------------------------------------------------------------------------
# The 24 h failure count (A2)
# ---------------------------------------------------------------------------


def test_failure_count_sums_processing_errors_for_a_queue_fed_connector() -> None:
    cw = _FakeCloudWatch({"fail0": ([T1, T2], [3.0, 4.0])})
    gateway = MetricsGateway(cloudwatch_client=cw)

    assert gateway.get_failure_count("abcd1234efgh", failure_metrics_for(("browse",))) == 7
    (query,) = cw.calls[0]["MetricDataQueries"]
    assert 'MetricName="ProcessingErrors"' in query["Expression"]
    assert 'ConnectorId="abcd1234efgh"' in query["Expression"]
    # Every origin counts (realtime and sync).
    assert "Origin=" not in query["Expression"]
    span = cw.calls[0]["EndTime"] - cw.calls[0]["StartTime"]
    assert span.total_seconds() == 86400


def test_failure_count_for_a_sources_connector_reads_failed_observations_and_reads() -> None:
    cw = _FakeCloudWatch({"fail0": ([T1], [2.0]), "fail1": ([T1], [4.0])})
    gateway = MetricsGateway(cloudwatch_client=cw)

    assert gateway.get_failure_count("abcd1234efgh", failure_metrics_for(("sources",))) == 6
    expressions = [q["Expression"] for q in cw.calls[0]["MetricDataQueries"]]
    assert 'MetricName="SourceObservations"' in expressions[0]
    assert 'MetricName="ReadRangeRequests"' in expressions[1]
    assert all('Outcome="failed"' in e for e in expressions)


def test_failure_count_is_zero_without_data_or_cloudwatch() -> None:
    assert MetricsGateway(cloudwatch_client=_FakeCloudWatch()).get_failure_count("abcd") == 0
    assert MetricsGateway(cloudwatch_client=_RaisingCloudWatch()).get_failure_count("abcd") == 0


def test_an_id_that_is_not_an_id_is_never_searched() -> None:
    cw = _FakeCloudWatch()
    gateway = MetricsGateway(cloudwatch_client=cw)
    assert gateway.get_failure_count("x' OR '") == 0
    assert gateway.get_realtime_error_rate("x' OR '") == 0.0
    assert cw.calls == []


WEBHOOK_SERIES = [m["key"] for m in LIVE_SOURCE_METRICS if m.get("capability") == "notify"]


def test_the_webhook_series_apply_only_to_a_type_that_declares_notify() -> None:
    assert WEBHOOK_SERIES
    polling = MetricsGateway.applicable_series(_poll_connector(), ("poll", "sources"))
    assert not set(WEBHOOK_SERIES) & set(polling)
    notifying = MetricsGateway.applicable_series(_poll_connector(), ("poll", "sources", "notify"))
    assert set(WEBHOOK_SERIES) <= set(notifying)


def test_the_webhook_series_read_what_the_ingress_and_worker_emit() -> None:
    cid = "87fd5f29-0000-4000-8000-000000000000"
    cw = _FakeCloudWatch()
    MetricsGateway(cloudwatch_client=cw).get_connector_metrics(
        _poll_connector(cid), capabilities=("poll", "sources", "notify")
    )
    by_id = {q["Id"]: q for q in cw.calls[0]["MetricDataQueries"]}
    accepted = by_id["c0_webhookdeliveries"]["MetricStat"]["Metric"]
    assert accepted["MetricName"] == "WebhookDeliveries"
    assert accepted["Dimensions"] == [
        {"Name": "ConnectorId", "Value": cid},
        {"Name": "Outcome", "Value": "accepted"},
    ]
    assert by_id["c0_webhooklag"]["MetricStat"]["Stat"] == "Maximum"
    for query_id, metric in (
        ("c0_webhooknotifications", "WebhookNotifications"),
        ("c0_webhooknotificationsskipped", "WebhookNotificationsSkipped"),
        ("c0_webhookrepairs", "WebhookStatusRepairs"),
        ("c0_storerequests", "TamsStoreRequests"),
    ):
        assert f'MetricName="{metric}"' in by_id[query_id]["Expression"]
