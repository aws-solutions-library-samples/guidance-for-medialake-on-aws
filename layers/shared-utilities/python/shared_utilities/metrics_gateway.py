"""CloudWatch ``GetMetricData`` gateway — batching, paging, caching, degradation.

CloudWatch is the platform's health datastore. Nothing of ours polls it on a
schedule; instead the observability read path pulls whatever window an operator is
looking at, and reconstructs health history by replaying the pure scoring function
over the returned buckets. That makes this module the single hot path for every
health read, so four properties matter more than features:

**Batching under the hard cap.** ``GetMetricData`` accepts at most 500 metric
queries per call. A naive per-Lambda expansion across ~200 functions x 4 metrics
blows straight through it, so the standard definitions below use metric-math
``SEARCH`` expressions that collapse a whole domain into one query. :func:`count_queries`
exists so a test can assert the cap holds for the real domain list rather than
discovering it in production.

**Paging.** A single call can return a ``NextToken``; dropping it silently
truncates a time series, which looks like a metric that stopped rather than a
response that ended.

**A short class-level TTL cache.** Several administrators refreshing a dashboard,
or one page composing several panels, must not multiply CloudWatch calls. Class-level
so it survives warm invocations of the same container. ``GetMetricData`` is billed
per metric requested, which is precisely why the read path is on-demand rather than
polled — but that only pays off if repeated reads collapse.

**Graceful degradation.** A CloudWatch hiccup yields an empty series and a warning,
never a 500. An observability surface that goes down when the metric backend
wobbles is worse than useless: it fails exactly when it is needed.

Domain-specific query construction stays in the owning domain. This module knows
how to *ask* CloudWatch things and how to shape the answer; it does not know what a
connector or a pipeline is.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

__all__ = [
    "DEFAULT_PERIOD",
    "DEFAULT_WINDOW",
    "WINDOW_SECONDS",
    "Aggregation",
    "CloudWatchMetricsGateway",
    "MetricSeries",
    "aggregate_series",
    "count_queries",
    "health_gauge_query",
    "iso_timestamp",
    "lambda_domain_queries",
    "lambda_function_queries",
    "lambda_function_set_queries",
    "lambda_named_function_queries",
    "metric_stat_query",
    "queue_queries",
    "resolve_time_range",
    "rest_api_queries",
    "search_query",
]

#: Window label -> total lookback in seconds.
WINDOW_SECONDS: dict[str, int] = {
    "1h": 3600,
    "6h": 21600,
    "24h": 86400,
    "7d": 604800,
    "30d": 2592000,
}

#: Window label -> default bucket period in seconds, chosen to keep each series
#: under ~360 datapoints so a chart stays legible and the response stays small.
#: These also track CloudWatch's own retention granularity: 1-minute data is kept
#: 15 days, 5-minute for 63 days, 1-hour beyond that, so asking for a 60s period
#: over 30 days would return nothing for most of the range.
DEFAULT_PERIOD: dict[str, int] = {
    "1h": 60,
    "6h": 300,
    "24h": 300,
    "7d": 3600,
    "30d": 21600,
}

DEFAULT_WINDOW = "24h"

#: How per-subject series combine into a rollup. ``sum`` for counts; ``max`` for
#: gauges, because summing "oldest message age" across queues is meaningless.
Aggregation = str

MetricSeries = dict[str, Any]


def iso_timestamp(value: Any) -> str:
    """Render a CloudWatch timestamp as a UTC ISO-8601 string with a ``Z`` suffix."""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def resolve_time_range(
    window: str = DEFAULT_WINDOW,
    period: int | None = None,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime, int]:
    """Resolve a window label into ``(start, end, period_seconds)``.

    An unrecognised window falls back to the default rather than raising: a stale
    bookmark or a hand-typed query string should render the default view, not a 500.

    The start is floored to the period grid, and that alignment is load-bearing:
    ``GetMetricData`` anchors its datapoint grid to the request's ``StartTime``, not
    to epoch multiples of the period (verified live). A start of ``04:40:42`` makes
    every returned timestamp end in ``:42``, while the bucket axis is generated on
    epoch multiples — so every timestamp lookup missed, every bucket scored
    "unreported", and the whole timeline rendered "unknown" *with the data sitting
    right there in the response*. Flooring the start puts CloudWatch's grid and the
    axis on the same timestamps. The window grows by up to one period as a result,
    which is invisible; the misalignment was not.
    """
    seconds = WINDOW_SECONDS.get(window, WINDOW_SECONDS[DEFAULT_WINDOW])
    resolved_period = period or DEFAULT_PERIOD.get(window, 300)
    end = now or datetime.now(UTC)
    start_epoch = int((end - timedelta(seconds=seconds)).timestamp())
    if resolved_period > 0:
        start_epoch -= start_epoch % resolved_period
    start = datetime.fromtimestamp(start_epoch, tz=UTC)
    return start, end, resolved_period


# ---------------------------------------------------------------------------
# Query builders
# ---------------------------------------------------------------------------


def metric_stat_query(
    query_id: str,
    *,
    namespace: str,
    metric_name: str,
    dimensions: dict[str, str] | None = None,
    period: int = 300,
    stat: str = "Sum",
    return_data: bool = True,
) -> dict[str, Any]:
    """Build one concrete ``MetricStat`` query for a single named resource."""
    return {
        "Id": query_id,
        "ReturnData": return_data,
        "MetricStat": {
            "Metric": {
                "Namespace": namespace,
                "MetricName": metric_name,
                "Dimensions": [
                    {"Name": name, "Value": value} for name, value in (dimensions or {}).items()
                ],
            },
            "Period": period,
            "Stat": stat,
        },
    }


def search_query(
    query_id: str,
    *,
    expression: str,
    period: int = 300,
    label: str | None = None,
    return_data: bool = True,
) -> dict[str, Any]:
    """Build a metric-math query (typically a ``SEARCH`` + ``SUM``/``MAX`` wrapper).

    This is the mechanism that keeps the platform read under the 500-query cap: one
    query covers every matching resource instead of one query per resource, and the
    match set grows on its own as new Lambdas and queues are deployed.
    """
    query: dict[str, Any] = {
        "Id": query_id,
        "ReturnData": return_data,
        "Expression": expression,
        "Period": period,
    }
    if label:
        query["Label"] = label
    return query


def _search(namespace: str, dimension: str, prefix: str, metric: str, stat: str) -> str:
    """A CloudWatch SEARCH expression matching every resource with a name prefix.

    The term is deliberately **unquoted**. SEARCH term semantics, verified against a
    live deployment: a quoted term is an *exact* dimension-value match, so a quoted
    prefix like ``<prefix>-dev-assets`` matches no function at all — which rendered every
    domain "unknown". Unquoted, the term is split on non-alphanumerics into tokens
    (``ml2``, ``dev``, ``assets``) that must all appear in the value, which is what
    prefix matching against ``<prefix>-dev-assets-api`` actually requires. The tokens are
    a resource prefix and a domain name, both ``[a-z0-9_-]``, so nothing here needs
    escaping.
    """
    return f"SEARCH('{{{namespace},{dimension}}} MetricName=\"{metric}\" {prefix}', '{stat}')"


def lambda_domain_queries(
    domain: str,
    function_prefix: str,
    *,
    period: int = 300,
) -> list[dict[str, Any]]:
    """Aggregate ``AWS/Lambda`` health signals for every function in one domain.

    Four queries per domain regardless of how many functions it owns. Errors and
    throttles are summed; duration is a p95 maximum across functions, since the
    worst function in a domain is what an operator needs to see rather than an
    average that hides it.
    """
    prefix = f"{domain}_"

    def expr(wrapper: str, metric: str, stat: str) -> str:
        inner = _search("AWS/Lambda", "FunctionName", function_prefix, metric, stat)
        return f"{wrapper}({inner})"

    return [
        search_query(
            f"{prefix}errors",
            expression=expr("SUM", "Errors", "Sum"),
            period=period,
            label=f"{domain} errors",
        ),
        search_query(
            f"{prefix}throttles",
            expression=expr("SUM", "Throttles", "Sum"),
            period=period,
            label=f"{domain} throttles",
        ),
        search_query(
            f"{prefix}invocations",
            expression=expr("SUM", "Invocations", "Sum"),
            period=period,
            label=f"{domain} invocations",
        ),
        search_query(
            f"{prefix}duration_p95",
            expression=expr("MAX", "Duration", "p95"),
            period=period,
            label=f"{domain} p95 duration",
        ),
    ]


def lambda_function_queries(
    query_prefix: str,
    function_prefix: str,
    *,
    period: int = 300,
) -> list[dict[str, Any]]:
    """Per-*function* series for one domain, one SEARCH expression per metric.

    Unlike :func:`lambda_domain_queries`, which collapses a domain into four
    aggregate lines, this returns one line **per function** from each SEARCH — a
    bare ``SEARCH(...)`` without a ``SUM``/``MAX`` wrapper expands to a series per
    matching metric, each labelled with its ``FunctionName``. That is what lets the
    per-service page draw a line per Lambda without this module ever enumerating
    function names: a Lambda deployed tomorrow appears on its own the same way it
    does in the aggregate view.

    Five SEARCH expressions total regardless of function count, so a domain with
    forty functions costs the same five queries as one with two — the fan-out
    happens inside CloudWatch, not in the query list, which is what keeps a service
    page inside a single ``GetMetricData`` call. ``count_queries`` still counts each
    as one query, and ``_search_functions`` counts each as one SEARCH, so the batch
    splitter's caps apply unchanged.

    Concurrency is included here but not in the aggregate view: it is a per-function
    signal that only means something against one function's reserved limit, so it
    belongs on the drill-down and would be noise summed across a domain.
    """
    prefix = f"{query_prefix}_"

    def per_function(metric: str, stat: str) -> str:
        return _search("AWS/Lambda", "FunctionName", function_prefix, metric, stat)

    return [
        search_query(
            f"{prefix}fn_invocations",
            expression=per_function("Invocations", "Sum"),
            period=period,
            label="invocations",
        ),
        search_query(
            f"{prefix}fn_errors",
            expression=per_function("Errors", "Sum"),
            period=period,
            label="errors",
        ),
        search_query(
            f"{prefix}fn_throttles",
            expression=per_function("Throttles", "Sum"),
            period=period,
            label="throttles",
        ),
        search_query(
            f"{prefix}fn_duration_p95",
            expression=per_function("Duration", "p95"),
            period=period,
            label="p95 duration",
        ),
        search_query(
            f"{prefix}fn_concurrency",
            expression=per_function("ConcurrentExecutions", "Maximum"),
            period=period,
            label="concurrency",
        ),
    ]


#: The four aggregate Lambda signals a timeline row needs, as
#: ``(id_suffix, metric_name, per_function_stat, combine)``. Shared by the name
#: SEARCH and the tag-discovered builders so both produce the same ids.
_LAMBDA_ROW_METRICS: tuple[tuple[str, str, str, str], ...] = (
    ("errors", "Errors", "Sum", "SUM"),
    ("throttles", "Throttles", "Sum", "SUM"),
    ("invocations", "Invocations", "Sum", "SUM"),
    ("duration_p95", "Duration", "p95", "MAX"),
)

#: Per-function series on the service drill-down, as ``(id_suffix, metric, stat)``.
_LAMBDA_DETAIL_METRICS: tuple[tuple[str, str, str], ...] = (
    ("fn_invocations", "Invocations", "Sum"),
    ("fn_errors", "Errors", "Sum"),
    ("fn_throttles", "Throttles", "Sum"),
    ("fn_duration_p95", "Duration", "p95"),
    ("fn_concurrency", "ConcurrentExecutions", "Maximum"),
)


def lambda_function_set_queries(
    query_prefix: str,
    function_names: list[str] | tuple[str, ...],
    *,
    period: int = 300,
) -> list[dict[str, Any]]:
    """Aggregate Lambda signals over an explicit set of functions.

    The tag-attributed counterpart to :func:`lambda_domain_queries`: the same four
    returned ids (``{prefix}_errors`` …), but summed over named functions with
    metric math instead of matched by a name SEARCH. That is what lets a function
    whose name carries no domain token — ``<prefix>-dev-applyembeddedmetadatafn`` — count
    toward its domain.

    Returns ONE group: the per-function ``MetricStat`` queries (``ReturnData``
    false, so only the four aggregates come back) and the expressions that sum
    them. The expressions come first so a call's leading query always carries a
    top-level ``Period``. The group must travel in a single ``GetMetricData`` call
    — use :meth:`CloudWatchMetricsGateway.fetch_grouped`.
    """
    if not function_names:
        return []
    stats: list[dict[str, Any]] = []
    expressions: list[dict[str, Any]] = []
    for suffix, metric, stat, combine in _LAMBDA_ROW_METRICS:
        ids = []
        for index, name in enumerate(function_names):
            stat_id = f"{query_prefix}_f{index}_{suffix}"
            ids.append(stat_id)
            stats.append(
                metric_stat_query(
                    stat_id,
                    namespace="AWS/Lambda",
                    metric_name=metric,
                    dimensions={"FunctionName": name},
                    period=period,
                    stat=stat,
                    return_data=False,
                )
            )
        expressions.append(
            search_query(
                f"{query_prefix}_{suffix}",
                expression=f"{combine}([{','.join(ids)}])",
                period=period,
                label=f"{query_prefix} {suffix}",
            )
        )
    return expressions + stats


def lambda_named_function_queries(
    query_prefix: str,
    function_names: list[str] | tuple[str, ...],
    *,
    period: int = 300,
) -> list[dict[str, Any]]:
    """Per-function drill-down series for an explicit set of functions.

    One returned ``MetricStat`` per function per metric, ids
    ``{prefix}_f{index}_{suffix}``. The caller maps index back to name; ids are
    used rather than labels because a ``MetricStat`` label is not guaranteed to be
    the function name.
    """
    return [
        metric_stat_query(
            f"{query_prefix}_f{index}_{suffix}",
            namespace="AWS/Lambda",
            metric_name=metric,
            dimensions={"FunctionName": name},
            period=period,
            stat=stat,
        )
        for index, name in enumerate(function_names)
        for suffix, metric, stat in _LAMBDA_DETAIL_METRICS
    ]


def health_gauge_query(
    query_id_prefix: str,
    domain: str,
    *,
    period: int = 300,
) -> list[dict[str, Any]]:
    """The worst reported health band for one domain, from the health gauge.

    One query per domain covering every signal that domain publishes, because
    ``Maximum`` over the canonical ranks *is* worst-band-wins — see
    :mod:`shared_utilities.health_gauge`. A new dependency check added to a domain's
    health route is picked up here with no change, the same property the Lambda
    search expressions have.

    The search term is the domain name quoted, so it matches the ``Domain``
    dimension literally rather than as a token — without the quotes ``config``
    would also match a domain merely containing that word.
    """
    from shared_utilities.health_gauge import HEALTH_GAUGE_METRIC, HEALTH_GAUGE_NAMESPACE

    inner = (
        f"SEARCH('{{{HEALTH_GAUGE_NAMESPACE},Domain,Signal}} "
        f'MetricName="{HEALTH_GAUGE_METRIC}" "{domain}"\', \'Maximum\')'
    )
    return [
        search_query(
            f"{query_id_prefix}_health_rank",
            expression=f"MAX({inner})",
            period=period,
            label=f"{domain} health band",
        )
    ]


def queue_queries(
    query_prefix: str,
    queue_name: str,
    *,
    period: int = 300,
    include_age: bool = True,
) -> list[dict[str, Any]]:
    """Depth, in-flight and oldest-age signals for one named SQS queue.

    Depth uses ``Maximum`` rather than ``Average``: a backlog that spiked and drained
    inside a bucket is exactly the event worth seeing, and averaging hides it.
    """
    queries = [
        metric_stat_query(
            f"{query_prefix}_depth",
            namespace="AWS/SQS",
            metric_name="ApproximateNumberOfMessagesVisible",
            dimensions={"QueueName": queue_name},
            period=period,
            stat="Maximum",
        ),
        metric_stat_query(
            f"{query_prefix}_inflight",
            namespace="AWS/SQS",
            metric_name="ApproximateNumberOfMessagesNotVisible",
            dimensions={"QueueName": queue_name},
            period=period,
            stat="Maximum",
        ),
    ]
    if include_age:
        queries.append(
            metric_stat_query(
                f"{query_prefix}_age",
                namespace="AWS/SQS",
                metric_name="ApproximateAgeOfOldestMessage",
                dimensions={"QueueName": queue_name},
                period=period,
                stat="Maximum",
            )
        )
    return queries


def rest_api_queries(
    api_name: str,
    *,
    stage: str | None = None,
    period: int = 300,
) -> list[dict[str, Any]]:
    """Edge-level ``AWS/ApiGateway`` signals: request count, 4XX, 5XX and p95 latency."""
    dimensions = {"ApiName": api_name}
    if stage:
        dimensions["Stage"] = stage

    def api_query(query_id: str, metric_name: str, stat: str) -> dict[str, Any]:
        return metric_stat_query(
            query_id,
            namespace="AWS/ApiGateway",
            metric_name=metric_name,
            dimensions=dimensions,
            period=period,
            stat=stat,
        )

    return [
        api_query("api_count", "Count", "Sum"),
        api_query("api_4xx", "4XXError", "Sum"),
        api_query("api_5xx", "5XXError", "Sum"),
        api_query("api_latency_p95", "Latency", "p95"),
    ]


def count_queries(queries: list[dict[str, Any]]) -> int:
    """The number of metric queries a request would submit.

    Exists so a test can assert the real domain list stays under
    :attr:`CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL` — the cap is a hard AWS
    limit, and discovering it at runtime means a blank dashboard.
    """
    return len(queries)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def aggregate_series(
    series_by_subject: list[dict[str, float]],
    aggregation: Aggregation = "sum",
) -> dict[str, float]:
    """Combine several ``{iso_timestamp: value}`` maps into one.

    ``max`` for gauges, ``sum`` for counts. Timestamps present in only some inputs
    are preserved rather than dropped, so a subject that started reporting midway
    through a window still contributes.
    """
    combined: dict[str, float] = {}
    for series in series_by_subject:
        for timestamp, value in series.items():
            if timestamp not in combined:
                combined[timestamp] = value
            elif aggregation == "max":
                combined[timestamp] = max(combined[timestamp], value)
            else:
                combined[timestamp] += value
    return combined


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------


class CloudWatchMetricsGateway:
    """Fetches CloudWatch metric data with batching, paging, caching and degradation."""

    #: Stay under the ``GetMetricData`` hard limit of 500 metric queries per call.
    MAX_QUERIES_PER_CALL = 450

    #: The ``GetMetricData`` hard limit of 100 SEARCH functions per call.
    #:
    #: A separate cap from the query count, and the one that actually binds here:
    #: 23 domains at five SEARCH expressions each is 115 — comfortably inside the
    #: 450-query limit and over this one. CloudWatch rejects the *entire* call
    #: (``ValidationError: Maximum number of SEARCH functions (100) exceeded``),
    #: the gateway degrades to empty, and every domain renders "unknown" with no
    #: error anywhere a reader would look. Batches are therefore split on whichever
    #: cap is reached first.
    MAX_SEARCH_PER_CALL = 100

    #: Preferred queries per call, used to balance batch sizes rather than to cap them.
    #:
    #: The hard caps above decide how many calls are *required*; this decides how evenly
    #: the work is spread across them. Batches run concurrently, so the slowest one is
    #: the latency — a 100-query batch beside a 209-query batch means paying for the
    #: 209-query one. Roughly 80 keeps a full platform sweep in four comparable calls.
    TARGET_QUERIES_PER_CALL = 80

    #: Ceiling on concurrent ``GetMetricData`` calls.
    #:
    #: Four rather than two: the previous ``min(4, len(batches))`` was never reached
    #: because the greedy split only ever produced two batches. Bounded well under
    #: CloudWatch's request rate so a wide deployment cannot turn one page load into a
    #: throttling event — and the calls are I/O-bound, so more threads than this buys
    #: nothing on the API profile's single vCPU.
    MAX_CONCURRENT_CALLS = 4

    #: Bounded TTL for cached results. Class-level so it survives warm invocations
    #: of the same container, which is what collapses a page's several panels and
    #: several administrators' refreshes into one set of CloudWatch calls.
    CACHE_TTL_SECONDS = 30
    _cache: ClassVar[dict[tuple, tuple[float, Any]]] = {}

    def __init__(self, cloudwatch_client: Any = None, region: str | None = None) -> None:
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._cw = cloudwatch_client

    @property
    def cloudwatch(self) -> Any:
        """Lazily constructed client, so importing this module costs nothing."""
        if self._cw is None:
            self._cw = boto3.client("cloudwatch", region_name=self._region)
        return self._cw

    # -- cache ------------------------------------------------------------

    @classmethod
    def clear_cache(cls) -> None:
        """Drop all cached results (test hook / manual invalidation)."""
        cls._cache.clear()

    def cache_get(self, key: tuple) -> Any | None:
        entry = type(self)._cache.get(key)
        if entry is None:
            return None
        cached_at, value = entry
        if (time.monotonic() - cached_at) > self.CACHE_TTL_SECONDS:
            type(self)._cache.pop(key, None)
            return None
        return value

    def cache_put(self, key: tuple, value: Any) -> None:
        type(self)._cache[key] = (time.monotonic(), value)

    # -- fetch ------------------------------------------------------------

    def fetch(
        self,
        queries: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, list]]:
        """Run ``GetMetricData`` in batches and pages, returning ``{id: {t, v}}``.

        Never raises on a CloudWatch error: partial or empty series are returned so
        the caller can render "unknown" for the affected subjects instead of failing
        the whole page.
        """
        if not queries:
            return {}

        batches = list(self._batches(queries))
        if len(batches) == 1:
            return self._fetch_batch(batches[0], start, end)

        # Batches carry disjoint query ids, so they can run concurrently and merge
        # without conflict — in sequence, a sweep split by the SEARCH cap paid for
        # each call end to end. The lazy client is touched first so its
        # construction happens once, here, rather than racing in the pool; the
        # built client is thread-safe.
        _ = self.cloudwatch
        results: dict[str, dict[str, list]] = {}
        with ThreadPoolExecutor(max_workers=min(self.MAX_CONCURRENT_CALLS, len(batches))) as pool:
            for partial in pool.map(lambda batch: self._fetch_batch(batch, start, end), batches):
                results.update(partial)
        return results

    def _fetch_batch(
        self,
        batch: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, list]]:
        """One ``GetMetricData`` call, followed through its pages."""
        results: dict[str, dict[str, list]] = {}
        next_token: str | None = None
        try:
            while True:
                kwargs: dict[str, Any] = {
                    "MetricDataQueries": batch,
                    "StartTime": start,
                    "EndTime": end,
                    "ScanBy": "TimestampAscending",
                }
                if next_token:
                    kwargs["NextToken"] = next_token
                response = self.cloudwatch.get_metric_data(**kwargs)
                for item in response.get("MetricDataResults", []):
                    bucket = results.setdefault(item["Id"], {"t": [], "v": []})
                    bucket["t"].extend(item.get("Timestamps", []))
                    bucket["v"].extend(item.get("Values", []))
                next_token = response.get("NextToken")
                if not next_token:
                    break
        except ClientError as exc:
            logger.warning(
                "GetMetricData failed; returning partial metrics",
                extra={"error": str(exc), "batchSize": len(batch)},
            )
        return results

    @staticmethod
    def _search_functions(query: dict[str, Any]) -> int:
        """How many SEARCH functions one query contributes toward the per-call cap."""
        return str(query.get("Expression", "")).count("SEARCH(")

    def _batches(self, queries: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
        """Split queries into calls respecting both per-call caps, balanced by size.

        Order-preserving and greedy on the caps, as before — a batch closes when adding
        the next query would exceed either the 450-query or the 100-SEARCH limit (see
        :attr:`MAX_SEARCH_PER_CALL` for why the SEARCH cap is the one that binds here).

        **Why it also balances.** Greedy-on-caps alone produced badly lopsided calls, and
        because the batches run concurrently the *slowest* one sets the latency. At 23
        domains and ~60 queues the split was: batch 1 = 100 SEARCH expressions and
        nothing else, batch 2 = the remaining 25 SEARCH plus all ~180 queue queries and
        the API queries. Measured on the deployed stack those two took 0.99s and 1.64s —
        the whole fetch paid for the tail of an imbalance that carried no information.

        Aiming at an even share instead keeps every batch under the caps *and* under the
        size that made batch 2 slow. The number of batches is computed from the caps
        first, so this never produces more calls than correctness requires — and metric
        data is billed per metric requested, not per call, so a wider split costs the
        same.
        """
        if not queries:
            return

        total_searches = sum(self._search_functions(query) for query in queries)
        # The floor imposed by the two hard caps.
        required = max(
            1,
            -(-len(queries) // self.MAX_QUERIES_PER_CALL),
            -(-total_searches // self.MAX_SEARCH_PER_CALL),
        )
        # Then widen toward the concurrency ceiling while batches stay worth issuing, so
        # a sweep that only *just* fits in two calls still parallelises.
        target_batches = min(
            self.MAX_CONCURRENT_CALLS,
            max(required, -(-len(queries) // self.TARGET_QUERIES_PER_CALL)),
        )
        target_size = max(1, -(-len(queries) // target_batches))

        batch: list[dict[str, Any]] = []
        searches = 0
        for query in queries:
            count = self._search_functions(query)
            if batch and (
                len(batch) >= self.MAX_QUERIES_PER_CALL
                or searches + count > self.MAX_SEARCH_PER_CALL
                or len(batch) >= target_size
            ):
                yield batch
                batch, searches = [], 0
            batch.append(query)
            searches += count
        if batch:
            yield batch

    def fetch_cached(
        self,
        cache_key: tuple,
        queries: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, list]]:
        """:meth:`fetch` behind the bounded TTL cache."""
        cached = self.cache_get(cache_key)
        if cached is not None:
            return cached
        result = self.fetch(queries, start, end)
        self.cache_put(cache_key, result)
        return result

    # -- grouped fetch ----------------------------------------------------

    def fetch_grouped(
        self,
        groups: list[list[dict[str, Any]]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, list]]:
        """Like :meth:`fetch`, but never splits a group across two calls.

        A metric-math expression can only reference query ids in the **same**
        ``GetMetricData`` call. A domain's ``SUM([fn0_errors, fn1_errors, ...])`` and
        the per-function ``MetricStat`` queries it sums must therefore travel
        together; :meth:`fetch`'s batcher, which cuts anywhere, would orphan the
        expression and CloudWatch would reject the whole call.

        Groups are packed in order toward an even share per call, closing a call
        only between groups, under the same two hard caps. A single group larger
        than a call can hold is a caller bug — it is sent alone and CloudWatch's
        own validation reports it — so callers size their groups (see
        ``HealthComposer``).
        """
        groups = [group for group in groups if group]
        if not groups:
            return {}
        batches = list(self._pack(groups))
        if len(batches) == 1:
            return self._fetch_batch(batches[0], start, end)

        _ = self.cloudwatch
        results: dict[str, dict[str, list]] = {}
        with ThreadPoolExecutor(max_workers=min(self.MAX_CONCURRENT_CALLS, len(batches))) as pool:
            for partial in pool.map(lambda batch: self._fetch_batch(batch, start, end), batches):
                results.update(partial)
        return results

    def _pack(self, groups: list[list[dict[str, Any]]]) -> Iterator[list[dict[str, Any]]]:
        """Pack whole groups into calls, balanced the same way as :meth:`_batches`."""
        total = sum(len(group) for group in groups)
        total_searches = sum(self._search_functions(q) for group in groups for q in group)
        required = max(
            1,
            -(-total // self.MAX_QUERIES_PER_CALL),
            -(-total_searches // self.MAX_SEARCH_PER_CALL),
        )
        target_batches = min(
            self.MAX_CONCURRENT_CALLS,
            max(required, -(-total // self.TARGET_QUERIES_PER_CALL)),
        )
        target_size = max(1, -(-total // max(required, target_batches)))

        batch: list[dict[str, Any]] = []
        searches = 0
        for group in groups:
            group_searches = sum(self._search_functions(q) for q in group)
            if batch and (
                len(batch) + len(group) > self.MAX_QUERIES_PER_CALL
                or searches + group_searches > self.MAX_SEARCH_PER_CALL
                or len(batch) >= target_size
            ):
                yield batch
                batch, searches = [], 0
            batch.extend(group)
            searches += group_searches
        if batch:
            yield batch

    def fetch_grouped_cached(
        self,
        cache_key: tuple,
        groups: list[list[dict[str, Any]]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, list]]:
        """:meth:`fetch_grouped` behind the bounded TTL cache."""
        cached = self.cache_get(cache_key)
        if cached is not None:
            return cached
        result = self.fetch_grouped(groups, start, end)
        self.cache_put(cache_key, result)
        return result

    def fetch_labeled(
        self,
        queries: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, dict[str, list]]]:
        """Like :meth:`fetch`, but preserves the per-*label* fan-out of a SEARCH.

        A bare ``SEARCH(...)`` expression expands to one ``MetricDataResult`` **per
        matching metric**, all carrying the query's ``Id`` but a distinct ``Label``
        (the ``FunctionName``). :meth:`fetch` keys by ``Id`` alone and so merges
        those lines into one — correct for the aggregate queries that return a
        single result per ``Id``, and exactly wrong for the per-function view, where
        the whole point is to keep the functions apart.

        Returns ``{query_id: {label: {"t": [...], "v": [...]}}}``. The label falls
        back to the ``Id`` when CloudWatch returns none, so a non-SEARCH query still
        lands under a single, findable key.

        Kept as a separate method rather than a flag on :meth:`fetch` so the
        platform-wide hot path is untouched: this is only ever called by the
        single-domain service page, whose query list is small enough for one call.
        """
        if not queries:
            return {}

        results: dict[str, dict[str, dict[str, list]]] = {}
        batches = list(self._batches(queries))
        if len(batches) == 1:
            return self._fetch_labeled_batch(batches[0], start, end)

        _ = self.cloudwatch
        with ThreadPoolExecutor(max_workers=min(self.MAX_CONCURRENT_CALLS, len(batches))) as pool:
            for partial in pool.map(
                lambda batch: self._fetch_labeled_batch(batch, start, end), batches
            ):
                for query_id, by_label in partial.items():
                    results.setdefault(query_id, {}).update(by_label)
        return results

    def _fetch_labeled_batch(
        self,
        batch: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, dict[str, list]]]:
        """One ``GetMetricData`` call, keyed by ``(Id, Label)`` through its pages."""
        results: dict[str, dict[str, dict[str, list]]] = {}
        next_token: str | None = None
        try:
            while True:
                kwargs: dict[str, Any] = {
                    "MetricDataQueries": batch,
                    "StartTime": start,
                    "EndTime": end,
                    "ScanBy": "TimestampAscending",
                }
                if next_token:
                    kwargs["NextToken"] = next_token
                response = self.cloudwatch.get_metric_data(**kwargs)
                for item in response.get("MetricDataResults", []):
                    query_id = item["Id"]
                    label = item.get("Label") or query_id
                    bucket = results.setdefault(query_id, {}).setdefault(label, {"t": [], "v": []})
                    bucket["t"].extend(item.get("Timestamps", []))
                    bucket["v"].extend(item.get("Values", []))
                next_token = response.get("NextToken")
                if not next_token:
                    break
        except ClientError as exc:
            logger.warning(
                "GetMetricData (labeled) failed; returning partial metrics",
                extra={"error": str(exc), "batchSize": len(batch)},
            )
        return results

    def fetch_labeled_cached(
        self,
        cache_key: tuple,
        queries: list[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, dict[str, list]]]:
        """:meth:`fetch_labeled` behind the bounded TTL cache."""
        cached = self.cache_get(cache_key)
        if cached is not None:
            return cached
        result = self.fetch_labeled(queries, start, end)
        self.cache_put(cache_key, result)
        return result

    # -- shaping ----------------------------------------------------------

    @staticmethod
    def points(results: dict[str, dict[str, list]], query_id: str) -> dict[str, float]:
        """One query's result as ``{iso_timestamp: value}``."""
        raw = results.get(query_id)
        if not raw:
            return {}
        return {
            iso_timestamp(timestamp): float(value)
            for timestamp, value in zip(raw["t"], raw["v"], strict=False)
        }

    @staticmethod
    def labeled_points(
        results: dict[str, dict[str, dict[str, list]]], query_id: str
    ) -> dict[str, dict[str, float]]:
        """A labeled query's fan-out as ``{label: {iso_timestamp: value}}``.

        The per-function counterpart to :meth:`points`, reading the ``(Id, Label)``
        shape that :meth:`fetch_labeled` produces. An absent id yields an empty map
        rather than raising, so a domain whose functions reported nothing renders as
        "no data" instead of failing the page.
        """
        by_label = results.get(query_id)
        if not by_label:
            return {}
        shaped: dict[str, dict[str, float]] = {}
        for label, raw in by_label.items():
            shaped[label] = {
                iso_timestamp(timestamp): float(value)
                for timestamp, value in zip(raw["t"], raw["v"], strict=False)
            }
        return shaped

    @staticmethod
    def latest(points: dict[str, float], default: float = 0.0) -> float:
        """The most recent value in a series, or ``default`` when it is empty.

        The caller must distinguish "no data" from "zero" itself — an empty series
        means unknown, and letting it default to 0.0 silently is how a service that
        stopped reporting starts looking healthy.
        """
        if not points:
            return default
        return points[max(points)]

    @staticmethod
    def series_payload(
        metric: str,
        label: str,
        unit: str,
        points: dict[str, float],
    ) -> MetricSeries:
        """Shape one series for the API, timestamp-ordered."""
        return {
            "metric": metric,
            "label": label,
            "unit": unit,
            "datapoints": [
                {"t": timestamp, "v": points[timestamp]} for timestamp in sorted(points)
            ],
        }
