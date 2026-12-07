"""CloudWatch metrics gateway for connector SQS + Lambda time-series.

Reads AWS-native CloudWatch metrics (``AWS/SQS``, ``AWS/Lambda``) for each
connector's ingestion queue, two DLQs, and ingest Lambda via ``GetMetricData``,
and aggregates them across a tenant's connectors.

Per-connector resource naming (see ``domain/naming.py``;
``short_id = connector_id[:8]``, ``base = {resource_prefix}-{environment}-connector-{short_id}``):
  - ingestion queue: ``{base}-ingestion``
  - DLQ tier 1:      ``{base}-dlq``
  - DLQ tier 2:      ``{base}-lambda-dlq``
  - ingest Lambda:   ``{base}-ingest``

Queue names are read from the stored ``*_url`` connector attributes, and queue series
are only queried — and only returned — for a connector that has the queue: a ``poll``
connector (a live-source worker on a schedule) has no ingestion queue or DLQ, and a
measured-looking zero for a queue that does not exist is a false statement. The worker's
function name is the one the provisioner stored (``lambda_function_name``: ``{base}-ingest``
for an S3 connector, ``{base}-poll`` for a poll connector), falling back to
``ConnectorResourceNames.ingest_lambda`` for a record that predates the field.

Each returned series carries ``overview``: whether the connector's Overview chart plots it.
The backend decides from what was provisioned and from the connector's capabilities, so
the page stays type-blind (it never asks which type it is looking at).

A connector that declares ``sources`` also gets the live-source series
(:data:`LIVE_SOURCE_METRICS`), read from what its worker emits in ``MediaLake/Connectors``
(``shared_utilities.live_sources.metrics``): observations and range reads by outcome, their
p95 durations, the newest head's lag, store failures, derived assets created, analysis
windows announced and observes a tick could not start; and, for one that also declares
``create_derived_asset_sources``, how its derived assets' store copies go (copies written,
segments registered, write failures, copies deleted, seconds missing). Its Overview chart plots the
observations and range reads, not Lambda invocations: its worker answers every failure as a
result, so those are what say whether it works.

"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.naming import ConnectorResourceNames
from shared_utilities.live_sources import metrics as live

logger = Logger(child=True)

# Window label -> total lookback in seconds.
WINDOW_SECONDS: dict[str, int] = {
    "1h": 3600,
    "6h": 21600,
    "24h": 86400,
    "7d": 604800,
    "30d": 2592000,
}

# Window label -> default period (seconds), chosen to keep <= ~360 datapoints.
DEFAULT_PERIOD: dict[str, int] = {
    "1h": 60,
    "6h": 300,
    "24h": 300,
    "7d": 3600,
    "30d": 21600,
}

DEFAULT_WINDOW = "24h"

#: CloudWatch SQS metrics publish ~1/min and land a couple of minutes behind
#: wall-clock. Querying up to ``now`` returns empty trailing periods, which the
#: UI charts as a false cliff (the line "goes up then shows nothing"). The
#: window's end is therefore clamped back by this allowance and aligned to a
#: period boundary so the final bucket is complete data, never a partial one
#: (a partial Sum bucket under-reports and reads as a dip).
METRIC_PUBLISH_DELAY_SECONDS = 120

# Custom (EMF) namespace the connector Worker emits under (set via POWERTOOLS_METRICS_NAMESPACE
# by the provisioner). Health's realtime error rate reads origin-tagged custom metrics here,
# NOT native AWS/Lambda Errors (which aggregate both the realtime + sync ESMs).
CONNECTOR_METRICS_NAMESPACE = live.DEFAULT_NAMESPACE

# Logical metrics surfaced to the UI. ``aggregation`` is how per-connector series
# are combined into the tenant-wide aggregate: ``sum`` for counts, ``max`` for the
# oldest-message-age gauge (summing ages is meaningless).
LOGICAL_METRICS: list[dict[str, str]] = [
    {"key": "queueBacklog", "label": "Queue backlog", "unit": "Count", "aggregation": "sum"},
    {
        # Arrival-side activity: messages ENQUEUED onto the ingestion queue
        # (NumberOfMessagesSent). ``messagesReceived`` below is drain-side
        # (consumer receives) — during a Worker stall it reads zero while
        # objects are still pouring in, so arrivals get their own series.
        "key": "messagesSent",
        "label": "Objects queued",
        "unit": "Count",
        "aggregation": "sum",
    },
    {
        "key": "messagesReceived",
        "label": "Messages received",
        "unit": "Count",
        "aggregation": "sum",
    },
    {
        "key": "oldestMessageAge",
        "label": "Oldest message age",
        "unit": "Seconds",
        "aggregation": "max",
    },
    {"key": "dlqDepth", "label": "DLQ depth", "unit": "Count", "aggregation": "sum"},
    {
        "key": "dlqOldestAge",
        "label": "DLQ oldest message age",
        "unit": "Seconds",
        "aggregation": "max",
    },
    {"key": "invocations", "label": "Lambda invocations", "unit": "Count", "aggregation": "sum"},
    {"key": "errors", "label": "Lambda errors", "unit": "Count", "aggregation": "sum"},
]

#: The live-source series, for a connector that declares ``sources``. ``name`` and
#: ``outcome`` are what the worker emits (``shared_utilities.live_sources.metrics``);
#: ``stat`` is how a period is read (``search`` sums every ``Kind`` of the metric).
#: A series applies to a connector that declares ``capability`` (``sources`` when unnamed).
CREATE_DERIVED_ASSET_SOURCES = "create_derived_asset_sources"
#: The capability of a type whose remote system pushes changes (webhook mode).
NOTIFY = "notify"
LIVE_SOURCE_METRICS: list[dict[str, str]] = [
    {
        "key": "observations",
        "label": "Observations",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.SOURCE_OBSERVATIONS,
        "outcome": live.OUTCOME_OK,
        "stat": "Sum",
    },
    {
        "key": "observationsFailed",
        "label": "Failed observations",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.SOURCE_OBSERVATIONS,
        "outcome": live.OUTCOME_FAILED,
        "stat": "Sum",
    },
    {
        "key": "observeDurationP95",
        "label": "Observe time (p95)",
        "unit": "Milliseconds",
        "aggregation": "max",
        "name": live.OBSERVE_DURATION_MS,
        "stat": "p95",
    },
    {
        "key": "headLag",
        "label": "Head lag (max)",
        "unit": "Seconds",
        "aggregation": "max",
        "name": live.SOURCE_HEAD_LAG_SECONDS,
        "stat": "Maximum",
    },
    {
        "key": "storeErrors",
        "label": "Store errors",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.STORE_ERRORS,
        "stat": "search",
    },
    {
        "key": "rangeReads",
        "label": "Range reads",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.READ_RANGE_REQUESTS,
        "outcome": live.OUTCOME_OK,
        "stat": "Sum",
    },
    {
        "key": "rangeReadsFailed",
        "label": "Failed range reads",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.READ_RANGE_REQUESTS,
        "outcome": live.OUTCOME_FAILED,
        "stat": "Sum",
    },
    {
        "key": "rangeReadDurationP95",
        "label": "Range read time (p95)",
        "unit": "Milliseconds",
        "aggregation": "max",
        "name": live.READ_RANGE_DURATION_MS,
        "stat": "p95",
    },
    {
        "key": "derivedAssets",
        "label": "Derived assets registered",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.DERIVED_ASSETS_REGISTERED,
        "stat": "Sum",
    },
    {
        "key": "windowsAnnounced",
        "label": "Analysis windows announced",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.ANALYSIS_WINDOWS_ANNOUNCED,
        "stat": "Sum",
    },
    {
        "key": "tickFanoutFailures",
        "label": "Observes not started",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.TICK_FANOUT_FAILURES,
        "stat": "Sum",
    },
    # A worker that creates TAMS sources for its derived assets also reports how the
    # copies go. ``capability`` names what a connector must declare for these to apply.
    {
        "key": "cutsWritten",
        "label": "Derived asset sources written",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.CUTS_WRITTEN,
        "stat": "Sum",
        "capability": CREATE_DERIVED_ASSET_SOURCES,
    },
    {
        "key": "cutSegments",
        "label": "Segments registered on derived asset sources",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.CUT_SEGMENTS_REGISTERED,
        "stat": "Sum",
        "capability": CREATE_DERIVED_ASSET_SOURCES,
    },
    {
        "key": "cutWriteFailures",
        "label": "Derived asset source write failures",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.CUT_WRITE_FAILURES,
        "stat": "search",
        "capability": CREATE_DERIVED_ASSET_SOURCES,
    },
    {
        "key": "cutsDeleted",
        "label": "Derived asset sources deleted",
        "unit": "Count",
        "aggregation": "sum",
        "name": live.CUTS_DELETED,
        "stat": "Sum",
        "capability": CREATE_DERIVED_ASSET_SOURCES,
    },
    {
        "key": "cutGapSeconds",
        "label": "Seconds missing from derived asset sources",
        "unit": "Seconds",
        "aggregation": "sum",
        "name": live.CUT_GAP_SECONDS,
        "stat": "Sum",
        "capability": CREATE_DERIVED_ASSET_SOURCES,
    },
    # A worker whose type declares ``notify`` (webhook mode) also reports its store
    # webhook: what the ingress accepted and refused, what reached the worker, what it
    # skipped, how late hints arrive, repairs, checks, rotations and store reads.
    *(
        {**series, "capability": NOTIFY}
        for series in (
            {
                "key": "webhookDeliveries",
                "label": "Webhook deliveries accepted",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_DELIVERIES,
                "outcome": "accepted",
                "stat": "Sum",
            },
            {
                "key": "webhookDeliveriesRejected",
                "label": "Webhook deliveries refused",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_DELIVERIES,
                "outcome": "rejected",
                "stat": "Sum",
            },
            {
                "key": "webhookDeliveriesFailed",
                "label": "Webhook deliveries failed",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_DELIVERIES,
                "outcome": "failed",
                "stat": "Sum",
            },
            {
                "key": "webhookVerifyFailures",
                "label": "Webhook key refusals",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_VERIFY_FAILURES,
                "stat": "Sum",
            },
            {
                "key": "webhookNotifications",
                "label": "Webhook notifications handled",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_NOTIFICATIONS,
                "stat": "search",
            },
            {
                "key": "webhookNotificationsSkipped",
                "label": "Webhook notifications skipped",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_NOTIFICATIONS_SKIPPED,
                "stat": "search",
            },
            {
                "key": "webhookLag",
                "label": "Webhook lag (max)",
                "unit": "Seconds",
                "aggregation": "max",
                "name": live.WEBHOOK_LAG_SECONDS,
                "stat": "Maximum",
            },
            {
                "key": "webhookRepairs",
                "label": "Store webhook repairs",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_STATUS_REPAIRS,
                "stat": "search",
            },
            {
                "key": "webhookChecksFailed",
                "label": "Failed store webhook checks",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_CHECKS,
                "outcome": live.OUTCOME_FAILED,
                "stat": "Sum",
            },
            {
                "key": "webhookRotations",
                "label": "Webhook key rotations",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.WEBHOOK_ROTATIONS,
                "stat": "Sum",
            },
            {
                "key": "storeRequests",
                "label": "Store requests",
                "unit": "Count",
                "aggregation": "sum",
                "name": live.TAMS_STORE_REQUESTS,
                "stat": "search",
            },
        )
    ),
]

_ALL_METRICS = [*LOGICAL_METRICS, *LIVE_SOURCE_METRICS]
_LOGICAL_BY_KEY = {m["key"]: m for m in _ALL_METRICS}

#: Series read from the ingestion queue; returned only when the connector has one.
_INGESTION_QUEUE_METRICS = ("queueBacklog", "messagesSent", "messagesReceived", "oldestMessageAge")

#: What a connector's Overview chart plots, by kind. A queue-fed connector charts arrivals,
#: drains and its worker; a ``sources`` connector's worker answers every failure as a result
#: (it never raises), so Lambda ``errors`` reads 0 through real failures and is not charted
#: for it (it stays in the series list: a crash or timeout is still a Lambda error).
_OVERVIEW_WITH_QUEUE = frozenset({"messagesSent", "messagesReceived", "invocations", "errors"})
_OVERVIEW_WITHOUT_QUEUE = frozenset({"invocations", "errors"})
_OVERVIEW_SOURCES = frozenset(
    {"observations", "observationsFailed", "rangeReads", "rangeReadsFailed"}
)

#: The 24 h failure count's metrics (``MediaLake/Connectors``). An S3 worker emits
#: ``ProcessingErrors`` for each object that failed; a ``sources`` worker emits one
#: ``SourceObservations`` and one ``ReadRangeRequests`` datapoint per action with
#: ``Outcome`` = ``ok`` | ``failed`` (the live-source metric set,
#: ``shared_utilities.live_sources.metrics``).
FAILURE_METRICS_DEFAULT: tuple[tuple[str, str | None], ...] = (("ProcessingErrors", None),)
FAILURE_METRICS_SOURCES: tuple[tuple[str, str | None], ...] = (
    (live.SOURCE_OBSERVATIONS, live.OUTCOME_FAILED),
    (live.READ_RANGE_REQUESTS, live.OUTCOME_FAILED),
)

#: Connector ids are UUIDs; anything else is never interpolated into a SEARCH expression.
_SEARCHABLE_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def _queue_name_from_url(url: str | None) -> str | None:
    """Extract the SQS queue name (last path segment) from a queue URL."""
    if not url:
        return None
    return url.rstrip("/").rsplit("/", 1)[-1] or None


def failure_metrics_for(capabilities: Collection[str]) -> tuple[tuple[str, str | None], ...]:
    """The metrics that count a connector's failed work, by what its worker answers."""
    return FAILURE_METRICS_SOURCES if "sources" in capabilities else FAILURE_METRICS_DEFAULT


def _total(results: dict[str, dict[str, list]], query_id: str) -> float:
    raw = results.get(query_id)
    return float(sum(raw["v"])) if raw and raw.get("v") else 0.0


def _iso(ts: Any) -> str:
    """Render a CloudWatch timestamp as a UTC ISO-8601 string with a ``Z`` suffix."""
    if isinstance(ts, datetime):
        return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(ts)


class MetricsGateway:
    """Fetches and aggregates connector CloudWatch metrics via GetMetricData."""

    # Stay under the GetMetricData hard limit of 500 metric queries per call.
    MAX_QUERIES_PER_CALL = 450

    # Bounded TTL (seconds) for cached GetMetricData results. Metrics are polled by the
    # dashboard on a ~30-60s cadence; a short TTL collapses repeated reads (and the fleet
    # rollup's per-connector fan-out) into far fewer CloudWatch calls, staying well under
    # the account-wide GetMetricData rate limit. Class-level so it survives across warm
    # Lambda invocations of the same container.
    CACHE_TTL_SECONDS = 30
    _cache: dict[tuple, tuple[float, dict]] = {}

    def __init__(self, cloudwatch_client: Any = None, region: str | None = None) -> None:
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._cw = cloudwatch_client
        # Single source of truth for per-connector resource names — must match
        # the provisioner so reconstructed function names hit real resources.
        self._names = ConnectorResourceNames.from_env()

    @property
    def cloudwatch(self) -> Any:
        if self._cw is None:
            self._cw = boto3.client("cloudwatch", region_name=self._region)
        return self._cw

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    @classmethod
    def clear_cache(cls) -> None:
        """Drop all cached GetMetricData results (test hook / manual invalidation)."""
        cls._cache.clear()

    def _cache_get(self, key: tuple) -> dict | None:
        entry = MetricsGateway._cache.get(key)
        if entry is None:
            return None
        cached_at, value = entry
        if (time.monotonic() - cached_at) > self.CACHE_TTL_SECONDS:
            MetricsGateway._cache.pop(key, None)
            return None
        return value

    def _cache_put(self, key: tuple, value: dict) -> None:
        MetricsGateway._cache[key] = (time.monotonic(), value)

    def function_name(self, connector: Mapping[str, Any]) -> str:
        """The connector's worker function: the stored name, else the ingest name."""
        stored = connector.get("lambda_function_name")
        if isinstance(stored, str) and stored:
            return stored
        return self._names.ingest_lambda(str(connector.get("connector_id", "")))

    @staticmethod
    def applicable_series(
        connector: Mapping[str, Any], capabilities: Collection[str] = ()
    ) -> dict[str, bool]:
        """The logical series that apply to a connector, each with its ``overview`` flag.

        A series applies when the resource it is read from was provisioned: the ingestion
        queue's four only with ``sqs_queue_url``, DLQ depth with either DLQ, the tier-1 DLQ's
        age with ``dlq_tier1_url``. The worker's invocations and errors always apply, and
        the live-source series (:data:`LIVE_SOURCE_METRICS`) to a ``sources`` connector.
        """
        has_queue = bool(connector.get("sqs_queue_url"))
        applicable: list[str] = []
        if has_queue:
            applicable.extend(_INGESTION_QUEUE_METRICS)
        if connector.get("dlq_tier1_url") or connector.get("dlq_tier2_url"):
            applicable.append("dlqDepth")
        if connector.get("dlq_tier1_url"):
            applicable.append("dlqOldestAge")
        applicable.extend(("invocations", "errors"))
        if "sources" in capabilities:
            applicable.extend(
                m["key"]
                for m in LIVE_SOURCE_METRICS
                if m.get("capability", "sources") in capabilities
            )
        if has_queue:
            overview = _OVERVIEW_WITH_QUEUE
        elif "sources" in capabilities:
            overview = _OVERVIEW_SOURCES
        else:
            overview = _OVERVIEW_WITHOUT_QUEUE
        return {key: key in overview for key in applicable}

    def get_connector_metrics(
        self,
        connector: dict,
        window: str = DEFAULT_WINDOW,
        period: int | None = None,
        capabilities: Collection[str] = (),
    ) -> dict[str, Any]:
        """Return the logical time-series for a single connector (bounded-TTL cached)."""
        start, end, resolved_period = self._time_range(window, period)
        connector_id = connector.get("connector_id", "")
        applicable = self.applicable_series(connector, capabilities)
        cache_key = (
            "connector",
            connector_id,
            window,
            resolved_period,
            tuple(sorted(applicable.items())),
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        queries = self._connector_queries(0, connector, resolved_period, applicable)
        results = self._fetch(queries, start, end)
        result = {
            "connectorId": connector_id,
            "window": window,
            "period": resolved_period,
            "startTime": _iso(start),
            "endTime": _iso(end),
            "series": self._logical_series(0, results, applicable),
        }
        self._cache_put(cache_key, result)
        return result

    def get_aggregate_metrics(
        self,
        connectors: list[dict],
        window: str = DEFAULT_WINDOW,
        period: int | None = None,
        capabilities: Mapping[str, Collection[str]] | None = None,
    ) -> dict[str, Any]:
        """Return aggregate series plus a per-connector breakdown in one payload.

        Bounded-TTL cached and keyed by the (tenant-scoped) set of connector ids passed in,
        so the fleet rollup prefers a single cached pre-aggregation over per-connector fan-out
        and a tenant only ever sees a cache entry built from its own connectors.

        ``capabilities`` maps a connector id to what its version declares; each breakdown
        carries only the series that apply to that connector (:meth:`applicable_series`).
        The aggregate keeps every logical series: it sums what the fleet has.
        """
        capabilities = capabilities or {}
        start, end, resolved_period = self._time_range(window, period)

        cache_key = (
            "aggregate",
            tuple(sorted(c.get("connector_id", "") for c in connectors)),
            window,
            resolved_period,
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        applicable_by_idx = [
            self.applicable_series(
                connector, capabilities.get(connector.get("connector_id", ""), ())
            )
            for connector in connectors
        ]
        queries: list[dict] = []
        for idx, connector in enumerate(connectors):
            queries.extend(
                self._connector_queries(idx, connector, resolved_period, applicable_by_idx[idx])
            )
        results = self._fetch(queries, start, end) if queries else {}

        per_connector: list[dict[str, Any]] = []
        # accumulator[logical_key][iso_timestamp] -> value
        accumulator: dict[str, dict[str, float]] = {m["key"]: {} for m in _ALL_METRICS}

        for idx, connector in enumerate(connectors):
            series = self._logical_series(idx, results, applicable_by_idx[idx])
            per_connector.append(
                {
                    "connectorId": connector.get("connector_id", ""),
                    "connectorName": connector.get("name", ""),
                    "series": series,
                }
            )
            for entry in series:
                bucket = accumulator[entry["metric"]]
                aggregation = _LOGICAL_BY_KEY[entry["metric"]]["aggregation"]
                for point in entry["datapoints"]:
                    timestamp, value = point["t"], point["v"]
                    if aggregation == "max":
                        bucket[timestamp] = max(bucket.get(timestamp, value), value)
                    else:
                        bucket[timestamp] = bucket.get(timestamp, 0.0) + value

        # Every resource series, and each live-source one when any connector has it.
        aggregate_metrics = [
            *LOGICAL_METRICS,
            *(
                m
                for m in LIVE_SOURCE_METRICS
                if any(m["key"] in applicable for applicable in applicable_by_idx)
            ),
        ]
        aggregate_series = [
            {
                "metric": meta["key"],
                "label": meta["label"],
                "unit": meta["unit"],
                "overview": meta["key"] in _OVERVIEW_WITH_QUEUE,
                "datapoints": [
                    {"t": ts, "v": accumulator[meta["key"]][ts]}
                    for ts in sorted(accumulator[meta["key"]])
                ],
            }
            for meta in aggregate_metrics
        ]

        result = {
            "window": window,
            "period": resolved_period,
            "startTime": _iso(start),
            "endTime": _iso(end),
            "series": aggregate_series,
            "connectors": per_connector,
        }
        self._cache_put(cache_key, result)
        return result

    def get_realtime_error_rate(self, connector_id: str, window_seconds: int = 900) -> float:
        """Realtime Worker error rate (0..1) over a recent window, for health.

        Reads the origin-tagged custom metrics ``ProcessingErrors`` and ``ObjectsIngested``
        (namespace ``MediaLake/Connectors``, ``ConnectorId`` + ``Origin=realtime``) and
        returns ``errors / (errors + ingested)``. Degrades to ``0.0`` when there is no
        realtime traffic or CloudWatch is unavailable (never raises into the health read).

        Read through ``SEARCH``, not a fixed dimension set: the S3 worker emits with
        ``{ConnectorId, TenantId, Origin, service}`` (Powertools adds ``service``, the
        worker adds ``TenantId`` as a default dimension), and a ``MetricStat`` naming only
        ``ConnectorId`` + ``Origin`` matches none of it — the rate always read 0.
        """
        if not _SEARCHABLE_ID.match(connector_id or ""):
            return 0.0
        end = datetime.now(UTC)
        start = end - timedelta(seconds=window_seconds)
        results = self._fetch(
            [
                self._custom_sum_query(
                    "errs", "ProcessingErrors", connector_id, window_seconds, origin="realtime"
                ),
                self._custom_sum_query(
                    "ok", "ObjectsIngested", connector_id, window_seconds, origin="realtime"
                ),
            ],
            start,
            end,
        )
        errors = _total(results, "errs")
        processed = errors + _total(results, "ok")
        return (errors / processed) if processed > 0 else 0.0

    def get_failure_count(
        self,
        connector_id: str,
        failure_metrics: tuple[tuple[str, str | None], ...] = FAILURE_METRICS_DEFAULT,
        window_seconds: int = 86400,
    ) -> int:
        """How many worker failures a connector reported over a window (24 h by default).

        ``failure_metrics`` is a list of ``(metric name, outcome)``: each metric is summed
        across every dimension set carrying this ``ConnectorId`` (and, when given,
        ``Outcome``). Pick it with :func:`failure_metrics_for`. Degrades to 0 when
        CloudWatch is unavailable or nothing was reported.
        """
        if not _SEARCHABLE_ID.match(connector_id or ""):
            return 0
        end = datetime.now(UTC)
        start = end - timedelta(seconds=window_seconds)
        queries = [
            self._custom_sum_query(f"fail{i}", name, connector_id, 3600, outcome=outcome)
            for i, (name, outcome) in enumerate(failure_metrics)
        ]
        results = self._fetch(queries, start, end)
        return int(sum(_total(results, query["Id"]) for query in queries))

    @staticmethod
    def _custom_sum_query(
        query_id: str,
        metric_name: str,
        connector_id: str,
        period: int,
        *,
        origin: str | None = None,
        outcome: str | None = None,
    ) -> dict:
        """``SUM(SEARCH(...))`` over one ``MediaLake/Connectors`` metric for one connector.

        Quoted ``Name="value"`` terms are exact matches, so the connector id cannot match
        another connector's. Every interpolated value is a constant or a validated id.
        """
        terms = [
            f'Namespace="{CONNECTOR_METRICS_NAMESPACE}"',
            f'MetricName="{metric_name}"',
            f'ConnectorId="{connector_id}"',
        ]
        if origin:
            terms.append(f'Origin="{origin}"')
        if outcome:
            terms.append(f'Outcome="{outcome}"')
        return {
            "Id": query_id,
            "ReturnData": True,
            "Expression": f"SUM(SEARCH('{' '.join(terms)}', 'Sum', {period}))",
            "Period": period,
        }

    # -------------------------------------------------------------------------
    # Internals
    # -------------------------------------------------------------------------

    def _time_range(self, window: str, period: int | None) -> tuple[datetime, datetime, int]:
        seconds = WINDOW_SECONDS.get(window, WINDOW_SECONDS[DEFAULT_WINDOW])
        resolved_period = period or DEFAULT_PERIOD.get(window, 300)
        # Clamp the end to the newest COMPLETE period (see
        # METRIC_PUBLISH_DELAY_SECONDS): back off the publish delay, then align
        # down to a period boundary. The span stays exactly one window wide.
        end_epoch = int(datetime.now(UTC).timestamp()) - METRIC_PUBLISH_DELAY_SECONDS
        end_epoch -= end_epoch % resolved_period
        end = datetime.fromtimestamp(end_epoch, tz=UTC)
        start = end - timedelta(seconds=seconds)
        return start, end, resolved_period

    def _connector_queries(
        self,
        idx: int,
        connector: dict,
        period: int,
        applicable: Mapping[str, bool] | None = None,
    ) -> list[dict]:
        """Build the raw GetMetricData queries for one connector.

        Queue queries follow the stored queue URLs; the live-source queries are built only
        for the live-source series in ``applicable``.
        """
        ingestion = _queue_name_from_url(connector.get("sqs_queue_url"))
        dlq_t1 = _queue_name_from_url(connector.get("dlq_tier1_url"))
        dlq_t2 = _queue_name_from_url(connector.get("dlq_tier2_url"))
        function_name = self.function_name(connector)

        def sqs_query(query_id: str, queue_name: str, metric_name: str, stat: str) -> dict:
            return {
                "Id": query_id,
                "ReturnData": True,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/SQS",
                        "MetricName": metric_name,
                        "Dimensions": [{"Name": "QueueName", "Value": queue_name}],
                    },
                    "Period": period,
                    "Stat": stat,
                },
            }

        def lambda_query(query_id: str, metric_name: str, stat: str) -> dict:
            return {
                "Id": query_id,
                "ReturnData": True,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/Lambda",
                        "MetricName": metric_name,
                        "Dimensions": [{"Name": "FunctionName", "Value": function_name}],
                    },
                    "Period": period,
                    "Stat": stat,
                },
            }

        queries: list[dict] = []
        if ingestion:
            queries.append(
                sqs_query(
                    f"c{idx}_backlog", ingestion, "ApproximateNumberOfMessagesVisible", "Average"
                )
            )
            queries.append(
                sqs_query(f"c{idx}_received", ingestion, "NumberOfMessagesReceived", "Sum")
            )
            # Arrival-side activity (see LOGICAL_METRICS.messagesSent).
            queries.append(sqs_query(f"c{idx}_sent", ingestion, "NumberOfMessagesSent", "Sum"))
            queries.append(
                sqs_query(f"c{idx}_age", ingestion, "ApproximateAgeOfOldestMessage", "Maximum")
            )
        if dlq_t1:
            queries.append(
                sqs_query(f"c{idx}_dlq1", dlq_t1, "ApproximateNumberOfMessagesVisible", "Average")
            )
            # Tier-1 DLQ oldest-message age, charted on the same window.
            queries.append(
                sqs_query(f"c{idx}_dlq1age", dlq_t1, "ApproximateAgeOfOldestMessage", "Maximum")
            )
        if dlq_t2:
            queries.append(
                sqs_query(f"c{idx}_dlq2", dlq_t2, "ApproximateNumberOfMessagesVisible", "Average")
            )
        queries.append(lambda_query(f"c{idx}_inv", "Invocations", "Sum"))
        queries.append(lambda_query(f"c{idx}_err", "Errors", "Sum"))
        queries.extend(
            self._live_source_queries(
                idx, str(connector.get("connector_id", "")), period, applicable
            )
        )
        return queries

    def _live_source_queries(
        self,
        idx: int,
        connector_id: str,
        period: int,
        applicable: Mapping[str, bool] | None,
    ) -> list[dict]:
        """One query per applicable live-source series, on the worker's exact dimensions.

        The worker writes raw EMF with exactly ``{ConnectorId}`` or ``{ConnectorId, Outcome}``
        (no Powertools ``service`` dimension), so a ``MetricStat`` matches it; ``StoreErrors``
        is summed across its ``Kind`` values through ``SEARCH``.
        """
        if not applicable or not _SEARCHABLE_ID.match(connector_id):
            return []
        queries: list[dict] = []
        for meta in LIVE_SOURCE_METRICS:
            if meta["key"] not in applicable:
                continue
            query_id = f"c{idx}_{meta['key'].lower()}"
            if meta["stat"] == "search":
                query = self._custom_sum_query(query_id, meta["name"], connector_id, period)
                queries.append(query)
                continue
            dimensions = [{"Name": "ConnectorId", "Value": connector_id}]
            if meta.get("outcome"):
                dimensions.append({"Name": "Outcome", "Value": meta["outcome"]})
            queries.append(
                {
                    "Id": query_id,
                    "ReturnData": True,
                    "MetricStat": {
                        "Metric": {
                            "Namespace": CONNECTOR_METRICS_NAMESPACE,
                            "MetricName": meta["name"],
                            "Dimensions": dimensions,
                        },
                        "Period": period,
                        "Stat": meta["stat"],
                    },
                }
            )
        return queries

    def _fetch(
        self, queries: list[dict], start: datetime, end: datetime
    ) -> dict[str, dict[str, list]]:
        """Run GetMetricData in batches (+ NextToken pages) -> {id: {t, v}}."""
        results: dict[str, dict[str, list]] = {}
        for offset in range(0, len(queries), self.MAX_QUERIES_PER_CALL):
            batch = queries[offset : offset + self.MAX_QUERIES_PER_CALL]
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
                # Degrade gracefully: a CloudWatch hiccup yields empty series, not a 500.
                logger.warning(
                    "GetMetricData failed; returning partial metrics",
                    extra={"error": str(exc)},
                )
        return results

    def _logical_series(
        self,
        idx: int,
        results: dict[str, dict[str, list]],
        applicable: Mapping[str, bool],
    ) -> list[dict]:
        """Map a connector's raw query results into its applicable logical series."""

        def points(query_id: str) -> dict[str, float]:
            raw = results.get(query_id)
            if not raw:
                return {}
            return {_iso(ts): float(value) for ts, value in zip(raw["t"], raw["v"], strict=False)}

        dlq_combined: dict[str, float] = {}
        for source in (points(f"c{idx}_dlq1"), points(f"c{idx}_dlq2")):
            for timestamp, value in source.items():
                dlq_combined[timestamp] = dlq_combined.get(timestamp, 0.0) + value

        by_metric: dict[str, dict[str, float]] = {
            "queueBacklog": points(f"c{idx}_backlog"),
            "messagesSent": points(f"c{idx}_sent"),
            "messagesReceived": points(f"c{idx}_received"),
            "oldestMessageAge": points(f"c{idx}_age"),
            "dlqDepth": dlq_combined,
            "dlqOldestAge": points(f"c{idx}_dlq1age"),
            "invocations": points(f"c{idx}_inv"),
            "errors": points(f"c{idx}_err"),
            **{m["key"]: points(f"c{idx}_{m['key'].lower()}") for m in LIVE_SOURCE_METRICS},
        }

        return [
            {
                "metric": meta["key"],
                "label": meta["label"],
                "unit": meta["unit"],
                "overview": applicable[meta["key"]],
                "datapoints": [
                    {"t": ts, "v": by_metric[meta["key"]][ts]}
                    for ts in sorted(by_metric[meta["key"]])
                ],
            }
            for meta in _ALL_METRICS
            if meta["key"] in applicable
        ]
