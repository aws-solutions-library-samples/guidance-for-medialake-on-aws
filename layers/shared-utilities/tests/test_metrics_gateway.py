"""Tests for the CloudWatch GetMetricData gateway.

The gateway is the hot path for every health read, so the tests concentrate on the
four ways it can quietly go wrong in production:

* exceeding the hard 500-query cap (blank dashboard),
* dropping a ``NextToken`` page (a truncated series that looks like a metric which
  stopped),
* multiplying CloudWatch calls when several panels or admins read at once (a real
  cost line, since GetMetricData bills per metric requested),
* raising when CloudWatch wobbles (the observability surface failing exactly when
  it is needed).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest
from botocore.exceptions import ClientError
from shared_utilities.metrics_gateway import (
    DEFAULT_PERIOD,
    DEFAULT_WINDOW,
    WINDOW_SECONDS,
    CloudWatchMetricsGateway,
    aggregate_series,
    count_queries,
    iso_timestamp,
    lambda_domain_queries,
    lambda_function_queries,
    lambda_function_set_queries,
    lambda_named_function_queries,
    metric_stat_query,
    queue_queries,
    resolve_time_range,
    rest_api_queries,
    search_query,
)

NOW = datetime(2026, 7, 28, 12, 0, 0, tzinfo=UTC)

# The real domain list this gateway has to cover — mirrors
# LambdaLayers.DOMAIN_LAYER_NAMES in infra/constants/_layers.py.
DOMAINS = [
    "assets",
    "audit",
    "nodes",
    "indexes",
    "connectors",
    "pipelines",
    "permissions",
    "teams",
    "users",
    "tenants",
    "integrations",
    "config",
    "me",
    "agents",
    "entities",
    "prompts",
    "templates",
    "schema",
    "media",
    "search",
    "dashboard",
    "reviews",
]


class FakeCloudWatch:
    """Records calls and replays scripted GetMetricData responses."""

    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self.responses = responses or []
        self.calls: list[dict[str, Any]] = []

    def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if not self.responses:
            return {"MetricDataResults": []}
        return self.responses.pop(0)


class ExplodingCloudWatch:
    def __init__(self) -> None:
        self.calls = 0

    def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        raise ClientError(
            {"Error": {"Code": "Throttling", "Message": "Rate exceeded"}}, "GetMetricData"
        )


@pytest.fixture(autouse=True)
def _clear_cache():
    CloudWatchMetricsGateway.clear_cache()
    yield
    CloudWatchMetricsGateway.clear_cache()


# ---------------------------------------------------------------------------
# Time range
# ---------------------------------------------------------------------------


class TestResolveTimeRange:
    @pytest.mark.parametrize("window", sorted(WINDOW_SECONDS))
    def test_every_window_resolves(self, window):
        start, end, period = resolve_time_range(window, now=NOW)
        assert end == NOW
        span = (end - start).total_seconds()
        # The start is floored to the period grid, so the span may exceed the
        # nominal window by up to one period — never undershoot it.
        assert WINDOW_SECONDS[window] <= span < WINDOW_SECONDS[window] + period
        assert period == DEFAULT_PERIOD[window]

    @pytest.mark.parametrize("window", sorted(WINDOW_SECONDS))
    def test_the_start_lands_on_the_period_grid(self, window):
        """GetMetricData anchors its datapoint grid to the request StartTime, not to
        epoch multiples (verified live). An unaligned start therefore shifts every
        returned timestamp off the bucket axis: each lookup misses, every bucket
        scores "unreported", and the whole timeline renders "unknown" while the data
        sits right there in the response."""
        unaligned = NOW + timedelta(seconds=42, microseconds=123456)
        start, _, period = resolve_time_range(window, now=unaligned)
        assert int(start.timestamp()) % period == 0
        assert start.microsecond == 0

    def test_unknown_window_falls_back_to_the_default(self):
        """A stale bookmark should render the default view, not a 500."""
        _, _, period = resolve_time_range("nonsense", now=NOW)
        assert period == DEFAULT_PERIOD[DEFAULT_WINDOW]

    def test_explicit_period_wins(self):
        _, _, period = resolve_time_range("24h", period=17, now=NOW)
        assert period == 17

    def test_periods_respect_cloudwatch_retention_granularity(self):
        """1-minute data is only retained 15 days, so long windows need coarser buckets."""
        assert DEFAULT_PERIOD["1h"] == 60
        assert DEFAULT_PERIOD["7d"] >= 3600
        assert DEFAULT_PERIOD["30d"] >= 3600

    def test_bucket_counts_stay_chart_sized(self):
        for window, seconds in WINDOW_SECONDS.items():
            buckets = seconds / DEFAULT_PERIOD[window]
            assert buckets <= 400, f"{window} would return {buckets:.0f} datapoints"


# ---------------------------------------------------------------------------
# Query builders and the query cap
# ---------------------------------------------------------------------------


class TestQueryBuilders:
    def test_metric_stat_query_shape(self):
        query = metric_stat_query(
            "q1",
            namespace="AWS/SQS",
            metric_name="ApproximateNumberOfMessagesVisible",
            dimensions={"QueueName": "ml2-dev-index-assets-queue"},
            period=300,
            stat="Maximum",
        )
        assert query["Id"] == "q1"
        assert query["ReturnData"] is True
        assert query["MetricStat"]["Metric"]["Namespace"] == "AWS/SQS"
        assert query["MetricStat"]["Metric"]["Dimensions"] == [
            {"Name": "QueueName", "Value": "ml2-dev-index-assets-queue"}
        ]
        assert query["MetricStat"]["Stat"] == "Maximum"

    def test_metric_stat_query_without_dimensions(self):
        query = metric_stat_query("q1", namespace="NS", metric_name="M")
        assert query["MetricStat"]["Metric"]["Dimensions"] == []

    def test_search_query_carries_the_expression(self):
        query = search_query("q1", expression="SUM(SEARCH('...'))", period=60, label="lbl")
        assert query["Expression"] == "SUM(SEARCH('...'))"
        assert query["Label"] == "lbl"
        assert "MetricStat" not in query

    def test_queue_depth_uses_maximum_not_average(self):
        """A backlog that spiked and drained inside a bucket is the event worth seeing."""
        depth = next(q for q in queue_queries("q", "some-queue") if q["Id"] == "q_depth")
        assert depth["MetricStat"]["Stat"] == "Maximum"

    def test_queue_queries_can_omit_age(self):
        ids = {q["Id"] for q in queue_queries("q", "some-queue", include_age=False)}
        assert ids == {"q_depth", "q_inflight"}

    def test_rest_api_queries_cover_the_edge_signals(self):
        ids = {q["Id"] for q in rest_api_queries("ml2-dev-api", stage="v1")}
        assert ids == {"api_count", "api_4xx", "api_5xx", "api_latency_p95"}

    def test_rest_api_stage_is_optional(self):
        query = rest_api_queries("ml2-dev-api")[0]
        dimensions = {d["Name"] for d in query["MetricStat"]["Metric"]["Dimensions"]}
        assert dimensions == {"ApiName"}


class TestLambdaDomainQueries:
    def test_four_queries_per_domain_regardless_of_function_count(self):
        """SEARCH collapses a whole domain, so the cost is independent of fan-out."""
        assert count_queries(lambda_domain_queries("assets", "ml2-dev-lambda-assets")) == 4

    def test_uses_search_expressions_not_per_function_queries(self):
        for query in lambda_domain_queries("assets", "ml2-dev-lambda-assets"):
            assert "Expression" in query
            assert "SEARCH(" in query["Expression"]

    def test_query_ids_are_domain_scoped(self):
        ids = {q["Id"] for q in lambda_domain_queries("assets", "prefix")}
        assert ids == {
            "assets_errors",
            "assets_throttles",
            "assets_invocations",
            "assets_duration_p95",
        }

    def test_ids_are_unique_across_domains(self):
        queries = [q for d in DOMAINS for q in lambda_domain_queries(d, f"ml2-dev-lambda-{d}")]
        ids = [q["Id"] for q in queries]
        assert len(ids) == len(set(ids)), "duplicate query ids would silently overwrite results"

    def test_duration_uses_p95_maximum_across_functions(self):
        """The worst function in a domain is the signal; an average hides it."""
        query = next(
            q for q in lambda_domain_queries("assets", "p") if q["Id"] == "assets_duration_p95"
        )
        assert "'p95'" in query["Expression"]
        assert query["Expression"].startswith("MAX(")

    def test_full_domain_sweep_stays_under_the_hard_cap(self):
        """The whole point of SEARCH: 22 domains must fit in one GetMetricData call."""
        queries = [q for d in DOMAINS for q in lambda_domain_queries(d, f"ml2-dev-lambda-{d}")]
        queries += rest_api_queries("ml2-dev-api", stage="v1")
        total = count_queries(queries)
        assert total <= CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL, (
            f"{total} queries exceeds the batch size; a per-function expansion would "
            "blow the 500-query GetMetricData limit"
        )

    def test_a_naive_per_function_expansion_would_not_fit(self):
        """Documents why SEARCH is required rather than merely tidy."""
        functions_per_domain = 10
        naive = len(DOMAINS) * functions_per_domain * 4
        assert naive > CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL

    def test_the_search_term_is_unquoted_for_prefix_matching(self):
        """SEARCH term semantics, verified against a live deployment: a *quoted*
        term is an exact dimension-value match, so a quoted prefix like
        ``<prefix>-dev-assets`` matches no function at all — every domain rendered
        "unknown" while the SEARCH expressions looked perfectly reasonable.
        Unquoted, the term token-matches, which is what prefix matching against
        ``<prefix>-dev-assets-api`` actually requires."""
        for query in lambda_domain_queries("assets", "ml2-dev-assets"):
            assert '"ml2-dev-assets"' not in query["Expression"]
            assert " ml2-dev-assets'" in query["Expression"]


# ---------------------------------------------------------------------------
# Fetch: batching, paging, degradation
# ---------------------------------------------------------------------------


class TestFetch:
    def test_returns_empty_without_calling_cloudwatch_when_there_are_no_queries(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        assert gateway.fetch([], NOW - timedelta(hours=1), NOW) == {}
        assert fake.calls == []

    def test_maps_results_by_query_id(self):
        fake = FakeCloudWatch(
            [
                {
                    "MetricDataResults": [
                        {"Id": "q1", "Timestamps": [NOW], "Values": [3.0]},
                    ]
                }
            ]
        )
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        results = gateway.fetch([metric_stat_query("q1", namespace="N", metric_name="M")], NOW, NOW)
        assert results["q1"]["v"] == [3.0]

    def test_follows_next_token_pages(self):
        """Dropping a page truncates a series into a metric that looks like it stopped."""
        fake = FakeCloudWatch(
            [
                {
                    "MetricDataResults": [{"Id": "q1", "Timestamps": [NOW], "Values": [1.0]}],
                    "NextToken": "page2",
                },
                {
                    "MetricDataResults": [
                        {"Id": "q1", "Timestamps": [NOW + timedelta(minutes=5)], "Values": [2.0]}
                    ]
                },
            ]
        )
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        results = gateway.fetch([metric_stat_query("q1", namespace="N", metric_name="M")], NOW, NOW)
        assert results["q1"]["v"] == [1.0, 2.0]
        assert len(fake.calls) == 2
        assert fake.calls[1]["NextToken"] == "page2"

    def test_batches_above_the_query_cap(self):
        """Above the query cap the work is split, and no call exceeds the cap.

        The exact sizes are deliberately not pinned. Batching balances sizes rather than
        filling one call to the brim and leaving a remainder, because the batches run
        concurrently and the slowest one is the latency — a 450/5 split pays for the
        450-query call while a thread sits idle. What must hold is the cap and the
        conservation of queries.
        """
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [
            metric_stat_query(f"q{i}", namespace="N", metric_name="M")
            for i in range(CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL + 5)
        ]
        gateway.fetch(queries, NOW, NOW)

        assert len(fake.calls) >= 2
        sizes = [len(call["MetricDataQueries"]) for call in fake.calls]
        assert max(sizes) <= CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL
        assert sum(sizes) == len(queries)

    def test_batches_are_balanced_rather_than_filled_to_the_brim(self):
        """Concurrent calls mean the slowest one is the latency.

        The greedy-on-caps split produced 100 SEARCH queries in one call and 209 mixed
        queries in another for a real platform sweep; measured on the deployed stack
        those took 0.99s and 1.64s, so the fetch paid for an imbalance that carried no
        information. Sizes within a factor of two of each other is the property that
        stops the tail dominating.
        """
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        # Shaped like a real sweep: SEARCH expressions first, then a long MetricStat
        # tail, which is exactly the ordering that produced the lopsided split.
        queries = [
            search_query(f"s{i}", expression="SUM(SEARCH('...', 'Sum'))", period=300)
            for i in range(115)
        ] + [metric_stat_query(f"m{i}", namespace="N", metric_name="M") for i in range(184)]

        gateway.fetch(queries, NOW, NOW)

        sizes = [len(call["MetricDataQueries"]) for call in fake.calls]
        assert sum(sizes) == len(queries)
        assert max(sizes) <= 2 * min(sizes), f"batches are lopsided: {sorted(sizes)}"

    def test_search_heavy_calls_are_split_under_the_search_cap(self):
        """GetMetricData caps SEARCH functions at 100 per call — a separate, lower
        limit than the 500-query cap, and the one a real domain sweep hits first
        (23 domains x 5 SEARCH = 115). Exceeding it fails the *entire* call with a
        ValidationError, the gateway degrades to empty, and every domain renders
        "unknown" with no error anywhere a reader would look. Found live."""
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [
            search_query(f"s{i}", expression="SUM(SEARCH('...', 'Sum'))", period=300)
            for i in range(115)
        ]
        gateway.fetch(queries, NOW, NOW)
        assert len(fake.calls) == 2
        for call in fake.calls:
            searches = sum(
                str(q.get("Expression", "")).count("SEARCH(") for q in call["MetricDataQueries"]
            )
            assert searches <= CloudWatchMetricsGateway.MAX_SEARCH_PER_CALL

    def test_the_split_drops_and_duplicates_nothing(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [
            search_query(f"s{i}", expression="SUM(SEARCH('...', 'Sum'))", period=300)
            for i in range(115)
        ]
        gateway.fetch(queries, NOW, NOW)
        submitted = [q["Id"] for call in fake.calls for q in call["MetricDataQueries"]]
        # Calls run concurrently, so cross-call arrival order is scheduling; what
        # must hold is that every query travelled exactly once, and that each call
        # kept its own slice in order.
        assert sorted(submitted) == sorted(q["Id"] for q in queries)
        original = [q["Id"] for q in queries]
        for call in fake.calls:
            ids = [q["Id"] for q in call["MetricDataQueries"]]
            positions = [original.index(i) for i in ids]
            assert positions == sorted(positions)

    def test_metric_stat_queries_do_not_consume_the_search_budget(self):
        """Queue depth and REST API queries are plain MetricStat, and must not be
        counted against the SEARCH cap.

        Asserted per call rather than by counting calls: batching now also balances
        sizes, so the number of calls reflects the work rather than the caps alone. The
        invariant that matters is that no single call exceeds the 100-SEARCH limit while
        the MetricStat queries — 200 of them here, twice the cap — are carried without
        being miscounted as SEARCH.
        """
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [
            search_query(f"s{i}", expression="SUM(SEARCH('...', 'Sum'))", period=300)
            for i in range(100)
        ] + [metric_stat_query(f"m{i}", namespace="N", metric_name="M") for i in range(200)]

        gateway.fetch(queries, NOW, NOW)

        assert sum(len(call["MetricDataQueries"]) for call in fake.calls) == len(queries)
        for call in fake.calls:
            searches = sum(
                str(query.get("Expression", "")).count("SEARCH(")
                for query in call["MetricDataQueries"]
            )
            assert searches <= CloudWatchMetricsGateway.MAX_SEARCH_PER_CALL

    def test_scans_ascending_so_series_arrive_in_order(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        gateway.fetch([metric_stat_query("q1", namespace="N", metric_name="M")], NOW, NOW)
        assert fake.calls[0]["ScanBy"] == "TimestampAscending"

    def test_cloudwatch_failure_degrades_to_empty_not_an_exception(self):
        """An observability page must not fail when the metric backend wobbles."""
        exploding = ExplodingCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=exploding)
        results = gateway.fetch([metric_stat_query("q1", namespace="N", metric_name="M")], NOW, NOW)
        assert results == {}
        assert exploding.calls == 1

    def test_one_failed_batch_does_not_lose_the_other(self):
        import threading

        class HalfBroken:
            """Fails whichever batch asks for query ``q0``; batches run
            concurrently, so failure is keyed to content rather than call order."""

            def __init__(self) -> None:
                self._lock = threading.Lock()
                self.calls = 0

            def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
                with self._lock:
                    self.calls += 1
                ids = {q["Id"] for q in kwargs["MetricDataQueries"]}
                if "q0" in ids:
                    raise ClientError(
                        {"Error": {"Code": "Throttling", "Message": "no"}}, "GetMetricData"
                    )
                return {"MetricDataResults": [{"Id": "q1", "Timestamps": [NOW], "Values": [9.0]}]}

        gateway = CloudWatchMetricsGateway(cloudwatch_client=HalfBroken())
        queries = [
            metric_stat_query(f"q{i}", namespace="N", metric_name="M")
            for i in range(CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL + 1)
        ]
        results = gateway.fetch(queries, NOW, NOW)
        assert results["q1"]["v"] == [9.0]


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


class TestCache:
    def test_second_read_is_served_from_cache(self):
        fake = FakeCloudWatch(
            [{"MetricDataResults": [{"Id": "q1", "Timestamps": [NOW], "Values": [1.0]}]}]
        )
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [metric_stat_query("q1", namespace="N", metric_name="M")]
        first = gateway.fetch_cached(("k",), queries, NOW, NOW)
        second = gateway.fetch_cached(("k",), queries, NOW, NOW)
        assert first == second
        assert len(fake.calls) == 1

    def test_different_keys_do_not_share_entries(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [metric_stat_query("q1", namespace="N", metric_name="M")]
        gateway.fetch_cached(("a",), queries, NOW, NOW)
        gateway.fetch_cached(("b",), queries, NOW, NOW)
        assert len(fake.calls) == 2

    def test_cache_is_shared_across_instances(self):
        """Class-level, so it survives warm invocations of the same container."""
        fake = FakeCloudWatch()
        queries = [metric_stat_query("q1", namespace="N", metric_name="M")]
        CloudWatchMetricsGateway(cloudwatch_client=fake).fetch_cached(("k",), queries, NOW, NOW)
        CloudWatchMetricsGateway(cloudwatch_client=fake).fetch_cached(("k",), queries, NOW, NOW)
        assert len(fake.calls) == 1

    def test_entries_expire(self, monkeypatch):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [metric_stat_query("q1", namespace="N", metric_name="M")]

        # Drive BOTH reads off the fake clock. Patching only before the SECOND read
        # left the first entry stamped with the host's real time.monotonic(), which
        # on Linux is seconds since boot: on a CI runner with more than ~11.6 days
        # of uptime that real value exceeds the fixed fake time, so
        # `now - cached_at` went NEGATIVE, the entry never looked expired, and the
        # second read was served from cache (1 call, not 2). The test passed on a
        # freshly booted laptop and failed on a long-lived runner.
        clock = [1_000_000.0]
        monkeypatch.setattr("shared_utilities.metrics_gateway.time.monotonic", lambda: clock[0])

        gateway.fetch_cached(("k",), queries, NOW, NOW)
        clock[0] += CloudWatchMetricsGateway.CACHE_TTL_SECONDS + 1
        gateway.fetch_cached(("k",), queries, NOW, NOW)
        assert len(fake.calls) == 2

    def test_clear_cache_drops_everything(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        queries = [metric_stat_query("q1", namespace="N", metric_name="M")]
        gateway.fetch_cached(("k",), queries, NOW, NOW)
        CloudWatchMetricsGateway.clear_cache()
        gateway.fetch_cached(("k",), queries, NOW, NOW)
        assert len(fake.calls) == 2

    def test_ttl_is_short_enough_to_stay_current(self):
        assert 0 < CloudWatchMetricsGateway.CACHE_TTL_SECONDS <= 60


# ---------------------------------------------------------------------------
# Shaping
# ---------------------------------------------------------------------------


class TestShaping:
    RESULTS: ClassVar[dict[str, dict[str, list]]] = {
        "q1": {"t": [NOW, NOW + timedelta(minutes=5)], "v": [1.0, 4.0]}
    }

    def test_points_zips_timestamps_and_values(self):
        points = CloudWatchMetricsGateway.points(self.RESULTS, "q1")
        assert points == {
            iso_timestamp(NOW): 1.0,
            iso_timestamp(NOW + timedelta(minutes=5)): 4.0,
        }

    def test_points_for_a_missing_query_is_empty(self):
        assert CloudWatchMetricsGateway.points(self.RESULTS, "nope") == {}

    def test_points_tolerates_ragged_lengths(self):
        ragged = {"q": {"t": [NOW, NOW], "v": [1.0]}}
        assert len(CloudWatchMetricsGateway.points(ragged, "q")) == 1

    def test_latest_takes_the_most_recent(self):
        points = CloudWatchMetricsGateway.points(self.RESULTS, "q1")
        assert CloudWatchMetricsGateway.latest(points) == 4.0

    def test_latest_of_an_empty_series_uses_the_default(self):
        assert CloudWatchMetricsGateway.latest({}, default=-1.0) == -1.0

    def test_series_payload_is_timestamp_ordered(self):
        points = {
            iso_timestamp(NOW + timedelta(minutes=5)): 2.0,
            iso_timestamp(NOW): 1.0,
        }
        payload = CloudWatchMetricsGateway.series_payload("errors", "Errors", "Count", points)
        assert [p["v"] for p in payload["datapoints"]] == [1.0, 2.0]
        assert payload["metric"] == "errors"

    def test_iso_timestamp_uses_a_z_suffix(self):
        assert iso_timestamp(NOW).endswith("Z")

    def test_iso_timestamp_passes_through_non_datetimes(self):
        assert iso_timestamp("already-a-string") == "already-a-string"


class TestAggregateSeries:
    A: ClassVar[dict[str, float]] = {"t1": 1.0, "t2": 5.0}
    B: ClassVar[dict[str, float]] = {"t1": 2.0, "t3": 7.0}

    def test_sum_adds_overlapping_buckets(self):
        assert aggregate_series([self.A, self.B], "sum") == {"t1": 3.0, "t2": 5.0, "t3": 7.0}

    def test_max_takes_the_worst(self):
        """Summing an 'oldest message age' gauge across queues is meaningless."""
        assert aggregate_series([self.A, self.B], "max") == {"t1": 2.0, "t2": 5.0, "t3": 7.0}

    def test_partial_timestamps_are_preserved(self):
        """A subject that started reporting mid-window still contributes."""
        assert "t3" in aggregate_series([self.A, self.B], "sum")

    def test_empty_input_is_empty(self):
        assert aggregate_series([], "sum") == {}

    def test_does_not_mutate_the_inputs(self):
        aggregate_series([self.A, self.B], "sum")
        assert self.A == {"t1": 1.0, "t2": 5.0}


class TestLambdaFunctionQueries:
    def test_five_search_expressions_regardless_of_function_count(self):
        """The per-function fan-out happens inside CloudWatch, not in the query list —
        one bare SEARCH per metric, so the query count is fixed at five."""
        queries = lambda_function_queries("assets", "ml2-dev-assets")
        assert len(queries) == 5

    def test_every_query_is_a_bare_search_without_an_aggregate_wrapper(self):
        """A wrapped SEARCH (SUM/MAX) collapses to one line; a bare SEARCH expands to
        one line per function, which is the whole point of this builder."""
        for query in lambda_function_queries("assets", "ml2-dev-assets"):
            expr = query["Expression"]
            assert expr.startswith("SEARCH(")
            assert not expr.startswith(("SUM(", "MAX("))

    def test_it_includes_concurrency_which_the_aggregate_view_omits(self):
        ids = {q["Id"] for q in lambda_function_queries("assets", "ml2-dev-assets")}
        assert "assets_fn_concurrency" in ids

    def test_query_ids_are_prefix_scoped(self):
        ids = {q["Id"] for q in lambda_function_queries("assets", "ml2-dev-assets")}
        assert all(qid.startswith("assets_") for qid in ids)

    def test_each_search_counts_as_one_toward_the_search_cap(self):
        """The batch splitter caps on SEARCH functions; five bare SEARCH expressions
        contribute five, not more."""
        total = sum(
            q["Expression"].count("SEARCH(") for q in lambda_function_queries("a", "ml2-dev-a")
        )
        assert total == 5


class TestFetchLabeled:
    def _query(self, query_id: str) -> dict[str, Any]:
        return search_query(query_id, expression=f"SEARCH('{query_id}')")

    def test_a_search_that_fans_out_keeps_the_lines_apart_by_label(self):
        fake = FakeCloudWatch(
            responses=[
                {
                    "MetricDataResults": [
                        {"Id": "fn", "Label": "fn-a", "Timestamps": [NOW], "Values": [1.0]},
                        {"Id": "fn", "Label": "fn-b", "Timestamps": [NOW], "Values": [2.0]},
                    ]
                }
            ]
        )
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        result = gateway.fetch_labeled([self._query("fn")], NOW, NOW)

        assert set(result["fn"]) == {"fn-a", "fn-b"}
        assert result["fn"]["fn-a"]["v"] == [1.0]
        assert result["fn"]["fn-b"]["v"] == [2.0]

    def test_a_result_without_a_label_falls_back_to_the_query_id(self):
        fake = FakeCloudWatch(
            responses=[{"MetricDataResults": [{"Id": "q", "Timestamps": [NOW], "Values": [3.0]}]}]
        )
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        result = gateway.fetch_labeled([self._query("q")], NOW, NOW)
        assert result["q"]["q"]["v"] == [3.0]

    def test_no_queries_makes_no_call(self):
        fake = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=fake)
        assert gateway.fetch_labeled([], NOW, NOW) == {}
        assert fake.calls == []

    def test_labeled_points_shapes_one_query_as_label_to_timeseries(self):
        results = {
            "fn": {
                "fn-a": {"t": [NOW], "v": [1.0]},
                "fn-b": {"t": [NOW], "v": [2.0]},
            }
        }
        shaped = CloudWatchMetricsGateway.labeled_points(results, "fn")
        assert set(shaped) == {"fn-a", "fn-b"}
        assert list(shaped["fn-a"].values()) == [1.0]

    def test_labeled_points_of_an_absent_id_is_empty(self):
        assert CloudWatchMetricsGateway.labeled_points({}, "missing") == {}


class TestLambdaFunctionSetQueries:
    """Aggregates over an explicit, tag-discovered function set."""

    def test_returns_the_same_ids_as_the_name_search(self):
        """So the composer reads one set of ids whichever path produced them."""
        searched = {q["Id"] for q in lambda_domain_queries("assets", "ml2-dev-assets")}
        tagged = lambda_function_set_queries("assets", ["ml2-dev-a", "ml2-dev-b"])
        returned = {q["Id"] for q in tagged if q["ReturnData"]}
        assert returned == searched

    def test_sums_counts_and_maxes_latency_over_exact_function_names(self):
        queries = lambda_function_set_queries("assets", ["ml2-dev-a", "ml2-dev-b"], period=60)
        by_id = {q["Id"]: q for q in queries}
        assert by_id["assets_errors"]["Expression"] == "SUM([assets_f0_errors,assets_f1_errors])"
        assert by_id["assets_duration_p95"]["Expression"].startswith("MAX([")
        stat = by_id["assets_f1_errors"]["MetricStat"]
        assert stat["Metric"]["Dimensions"] == [{"Name": "FunctionName", "Value": "ml2-dev-b"}]
        assert stat["Stat"] == "Sum" and stat["Period"] == 60
        assert by_id["assets_f0_duration_p95"]["MetricStat"]["Stat"] == "p95"
        assert not by_id["assets_f0_errors"]["ReturnData"]

    def test_expressions_lead_the_group(self):
        """A call's first query must carry a top-level Period."""
        queries = lambda_function_set_queries("a", ["x"])
        assert all("Expression" in q for q in queries[:4])

    def test_no_functions_means_no_queries(self):
        assert lambda_function_set_queries("assets", []) == []

    def test_uses_no_search(self):
        queries = lambda_function_set_queries("assets", ["ml2-dev-a"])
        assert not any("SEARCH(" in q.get("Expression", "") for q in queries)


class TestLambdaNamedFunctionQueries:
    def test_five_returned_series_per_function_keyed_by_index(self):
        queries = lambda_named_function_queries("assets", ["ml2-dev-a", "ml2-dev-b"])
        assert len(queries) == 10
        assert all(q["ReturnData"] for q in queries)
        by_id = {q["Id"]: q for q in queries}
        concurrency = by_id["assets_f1_fn_concurrency"]["MetricStat"]
        assert concurrency["Metric"]["MetricName"] == "ConcurrentExecutions"
        assert concurrency["Metric"]["Dimensions"][0]["Value"] == "ml2-dev-b"


class TestFetchGrouped:
    def _group(self, prefix: str, size: int) -> list[dict]:
        return [search_query(f"{prefix}_{i}", expression="1", period=60) for i in range(size)]

    def test_no_group_is_split_across_calls(self):
        cloudwatch = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=cloudwatch)
        groups = [self._group(f"g{i}", 130) for i in range(7)]
        gateway.fetch_grouped(groups, NOW - timedelta(hours=1), NOW)

        assert len(cloudwatch.calls) > 1
        placement: dict[str, int] = {}
        for index, call in enumerate(cloudwatch.calls):
            assert len(call["MetricDataQueries"]) <= gateway.MAX_QUERIES_PER_CALL
            for query in call["MetricDataQueries"]:
                placement.setdefault(query["Id"].split("_")[0], index)
                assert placement[query["Id"].split("_")[0]] == index
        assert sum(len(c["MetricDataQueries"]) for c in cloudwatch.calls) == 7 * 130

    def test_the_search_cap_still_binds(self):
        cloudwatch = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=cloudwatch)
        groups = [lambda_domain_queries(d, f"ml2-dev-{d}") for d in DOMAINS[:30]]
        gateway.fetch_grouped(groups, NOW - timedelta(hours=1), NOW)
        for call in cloudwatch.calls:
            searches = sum(
                q.get("Expression", "").count("SEARCH(") for q in call["MetricDataQueries"]
            )
            assert searches <= gateway.MAX_SEARCH_PER_CALL

    def test_small_sweeps_are_one_call_and_empty_groups_are_dropped(self):
        cloudwatch = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=cloudwatch)
        gateway.fetch_grouped([[], self._group("a", 3), []], NOW - timedelta(hours=1), NOW)
        assert len(cloudwatch.calls) == 1
        assert gateway.fetch_grouped([[], []], NOW, NOW) == {}

    def test_a_failing_call_degrades_to_partial_results(self):
        gateway = CloudWatchMetricsGateway(cloudwatch_client=ExplodingCloudWatch())
        assert gateway.fetch_grouped([self._group("a", 2)], NOW - timedelta(hours=1), NOW) == {}

    def test_grouped_results_are_cached(self):
        cloudwatch = FakeCloudWatch()
        gateway = CloudWatchMetricsGateway(cloudwatch_client=cloudwatch)
        for _ in range(2):
            gateway.fetch_grouped_cached(
                ("k",), [self._group("a", 2)], NOW - timedelta(hours=1), NOW
            )
        assert len(cloudwatch.calls) == 1
