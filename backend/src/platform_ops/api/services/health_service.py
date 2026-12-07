"""Compose platform health on demand, per request. No stored snapshots.

**Why nothing is polled or stored.** The rejected alternative was a
scheduled prober writing a health snapshot every minute. For ~25 subjects that is
roughly 216,000 metric writes a day — call it $65/month — to keep a table warm
that nobody reads except while a human is looking at this page, which is a few
minutes a week. CloudWatch already retains everything the bands are derived from,
so this composes on request and the storage bill is zero. The corollary is that
the alerting path cannot be this page: alarms are the push path, and they
fire whether or not anyone has the tab open.

Per request this does four AWS round trips, all batched:

1. ``tag:GetResources`` for the managed-queue inventory (cached 5 min — it only
   changes on deploy).
2. One ``GetMetricData`` covering every domain, every queue and the REST API for
   the whole window (cached 30 s).
3. ``GetQueueAttributes`` per queue, in parallel, only for the queue table, where
   live depth genuinely matters and the CloudWatch value lags by minutes.
4. A capped query of the failed-message store for pending counts.

The metric call is one request regardless of how many domains and queues exist,
because :func:`~shared_utilities.metrics_gateway.lambda_domain_queries` uses
CloudWatch ``SEARCH`` expressions rather than one query per function. That is what
keeps this inside the ``API`` profile's 35-second timeout with room to spare, and
what stops a newly deployed Lambda from needing a code change here to be counted.
"""

from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, ClassVar

from aws_lambda_powertools import Logger
from domain.time_range import resolve_window
from domain.timeline import (
    DomainSeries,
    TimelineRow,
    bucket_axis,
    platform_row,
    thresholds_for_period,
    timeline_row,
)
from infra.function_discovery import DEFAULT_EXCLUDED_DOMAINS, FunctionDiscovery, FunctionInventory
from infra.queue_discovery import ManagedQueue, QueueDiscovery, QueueInventory
from infra.queue_metadata import queue_url_from_arn

from shared_utilities.health import HealthBand
from shared_utilities.metrics_gateway import (
    DEFAULT_WINDOW,
    CloudWatchMetricsGateway,
    aggregate_series,
    health_gauge_query,
    lambda_domain_queries,
    lambda_function_queries,
    lambda_function_set_queries,
    lambda_named_function_queries,
    queue_queries,
    resolve_time_range,
    rest_api_queries,
)
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

__all__ = [
    "ComposeScope",
    "MAX_PENDING_SCAN",
    "MAX_PENDING_SCAN_PER_DOMAIN",
    "PLATFORM_ROW_ID",
    "HealthComposer",
    "ObservabilityConfig",
    "clip_before",
]

#: Row id for the rollup row the timeline draws on top.
PLATFORM_ROW_ID = "platform"

#: Ceiling on the failed-message rows read for per-domain pending counts. The
#: number is a headline, not a report — the inbox itself paginates properly. An
#: uncapped scan here would let a dead-letter storm turn the health page into the
#: slowest request in the platform at precisely the moment it is being loaded.
#:
#: Retained as the aggregate ceiling this surface is willing to read; the counts are
#: gathered per domain, so :data:`MAX_PENDING_SCAN_PER_DOMAIN` is the value that
#: actually bounds each query.
MAX_PENDING_SCAN = 2000

#: Per-domain ceiling. Deliberately a per-domain budget rather than a slice of a
#: shared one: with a shared budget, one domain in a dead-letter storm would consume
#: it and every other domain would report a confident zero.
MAX_PENDING_SCAN_PER_DOMAIN = 200

#: Parallel pending-count queries. Matches the queue-depth fan-out — enough to keep
#: ~25 domains inside the API profile's timeout, bounded so a wide platform cannot
#: open an unbounded number of connections from one request.
PENDING_COUNT_CONCURRENCY = 8

#: Module-level, not per-request. The repository is thread-safe by building its
#: DynamoDB session per *thread*, so a pool whose threads die with the request
#: paid that construction cost — eight boto3 sessions — on every page load. A
#: persistent pool builds them once per warm container and reuses the connections.
#: Never shut down: Lambda freezes the container between invocations, and the pool
#: holds no work across them.
_PENDING_COUNT_POOL = ThreadPoolExecutor(
    max_workers=PENDING_COUNT_CONCURRENCY, thread_name_prefix="pending-counts"
)

#: One lane so the queue table's two independent reads overlap: live depth from SQS
#: and published oldest-message age from CloudWatch. Module-level for the same reason
#: as the pending-count pool — a per-request pool pays thread and client construction
#: on every page load. Never shut down; Lambda freezes the container between
#: invocations and this holds no work across them.
_QUEUE_AGE_LANE = ThreadPoolExecutor(max_workers=1, thread_name_prefix="queue-age")

#: One lane so the pending-count fan-out overlaps the metric fetch rather than following
#: it. Separate from :data:`_PENDING_COUNT_POOL`, which is the *width* of that fan-out —
#: this is the single thread that owns it while the request thread is busy on CloudWatch.
#: Module-level for the same container-lifecycle reason as the pools above.
_PENDING_LANE = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pending-lane")

#: CloudWatch query ids must match ``[a-z][a-zA-Z0-9_]*``. Domain names are mostly
#: safe already, but ``platform_ops`` and any future hyphenated name are not, so
#: everything is normalised rather than trusted.
_UNSAFE_ID_CHARS = re.compile(r"[^a-zA-Z0-9_]")


def clip_before(series: dict[str, float], cutoff: float | None, period: int) -> dict[str, float]:
    """Drop datapoints older than ``cutoff`` (epoch seconds), keeping its bucket.

    CloudWatch keys Lambda metrics by function **name**, so a function recreated
    under the same name — an environment torn down and redeployed — inherits its
    predecessor's history. Clipping at the current resource's creation time keeps
    a new deployment's charts and bands from showing a previous deployment's
    traffic. The bucket that contains ``cutoff`` is kept: it holds the first
    datapoints of the current resource.
    """
    if cutoff is None or not series:
        return series
    floor = cutoff - (cutoff % period) if period > 0 else cutoff
    kept: dict[str, float] = {}
    for stamp, value in series.items():
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            kept[stamp] = value
            continue
        if when >= floor:
            kept[stamp] = value
    return kept


def _query_id(value: str) -> str:
    """A CloudWatch-legal query id derived from an arbitrary name."""
    cleaned = _UNSAFE_ID_CHARS.sub("_", value).lstrip("_") or "x"
    return cleaned if cleaned[0].isalpha() else f"d_{cleaned}"


@dataclass(frozen=True, slots=True)
class ObservabilityConfig:
    """Deployment identity, read once from the environment.

    ``domains`` comes from the environment rather than a list in this file. The
    authoritative domain list is ``LambdaLayers.DOMAIN_LAYER_NAMES`` in
    ``infra/constants/_layers.py``; duplicating it here would create a second copy that
    drifts the first time somebody adds a domain, and the symptom would be a
    service silently missing from the platform view — the exact class of invisible
    gap this feature exists to remove.
    """

    resource_prefix: str
    environment: str
    region: str
    rest_api_name: str
    domains: tuple[str, ...]
    #: Domains tagged on functions but not shown as a service (build plumbing).
    excluded_domains: tuple[str, ...] = DEFAULT_EXCLUDED_DOMAINS

    @classmethod
    def from_env(cls) -> ObservabilityConfig:
        raw_domains = os.environ.get("OBSERVABILITY_DOMAINS", "")
        domains = tuple(sorted({part.strip() for part in raw_domains.split(",") if part.strip()}))
        resource_prefix = os.environ.get("RESOURCE_PREFIX", "")
        environment = os.environ.get("ENVIRONMENT", "")
        return cls(
            resource_prefix=resource_prefix,
            environment=environment,
            region=os.environ.get("AWS_REGION", "us-east-1"),
            rest_api_name=os.environ.get(
                "REST_API_NAME", f"{resource_prefix}-{environment}-api" if resource_prefix else ""
            ),
            domains=domains,
            excluded_domains=tuple(
                part.strip()
                for part in os.environ.get(
                    "OBSERVABILITY_EXCLUDED_DOMAINS", ",".join(DEFAULT_EXCLUDED_DOMAINS)
                ).split(",")
                if part.strip()
            ),
        )

    @property
    def name_prefix(self) -> str:
        """``{prefix}-{env}-`` — the filter that ignores other deployments.

        ``tag:GetResources`` is account-wide, so an account hosting two Media Lake
        deployments would otherwise show both in one timeline.
        """
        if not (self.resource_prefix and self.environment):
            return ""
        return f"{self.resource_prefix}-{self.environment}-"

    def lambda_prefix(self, domain: str) -> str:
        """The function-name search term for Lambdas owned by ``domain``.

        Functions are named ``{prefix}-{env}-{name}`` (``BaseLambdaConstruct``), and
        a domain's functions lead with the domain: ``<prefix>-dev-assets-api``. The
        previous spelling here — ``{prefix}-{env}-lambda-{domain}`` — described a
        convention no deployed function follows, so every domain's metric search
        matched nothing and the whole timeline rendered "unknown".

        Attribution by name is honest-but-partial: a worker whose name does not
        carry its domain (``<prefix>-dev-applyembeddedmetadatafn``) is not counted here.
        This is now only the **fallback**, used for a domain with no tag-discovered
        functions (tagging API unavailable, or a stack not yet redeployed with the
        ``medialake:domain`` tag); see :class:`infra.function_discovery.FunctionDiscovery`.
        """
        return f"{self.name_prefix}{domain}"


class ComposeScope(Enum):
    """How much of the platform a caller actually needs composed.

    Two values rather than one flag per signal, deliberately. The 30-second compose
    cache exists so that one page load's several panels share a single composition,
    and a scope per payload would shard that cache into entries nobody reuses. Two
    scopes keep the three heavyweight views on one shared entry while letting the
    one genuinely cheap view stop paying for the expensive one.

    ``FULL``
        Everything: per-domain Lambda metrics, per-queue metrics, the REST API
        series and the pending failed-message counts. Serves the timeline, the
        current-health summary and a single domain's detail — three views of one
        computation that must not be able to disagree with each other.

    ``API_ONLY``
        The four edge-level REST API series and nothing else. ``GET /metrics`` with
        no ``?domain=`` renders exactly those four series, but it used to compose the
        whole platform to get them: ~125 domain ``SEARCH`` expressions and ~180 queue
        queries were fetched, split across two ``GetMetricData`` calls because the
        SEARCH count exceeded CloudWatch's per-call cap, scored into bands, and then
        discarded unread. Measured at ~3.3s of handler time for four series that need
        one small call.
    """

    FULL = "full"
    API_ONLY = "api-only"


@dataclass(slots=True)
class ComposedHealth:
    """Everything one timeline request needs, computed once.

    Held together in one object because the timeline, the current-band summary and
    the per-domain issues are three views of the same computation. Splitting them
    into separate service calls would mean three CloudWatch reads per page and
    would let the summary card disagree with the right edge of the timeline.
    """

    window: str
    period: int
    start: str
    end: str
    axis: list[str] = field(default_factory=list)
    rows: list[TimelineRow] = field(default_factory=list)
    platform: TimelineRow | None = None
    inventory: QueueInventory = field(default_factory=QueueInventory)
    functions: FunctionInventory = field(default_factory=FunctionInventory)
    results: dict[str, dict[str, list]] = field(default_factory=dict)
    pending_by_domain: dict[str, int] = field(default_factory=dict)
    pending_capped: bool = False

    def row(self, domain: str) -> TimelineRow | None:
        return next((row for row in self.rows if row.id == domain), None)


class HealthComposer:
    """Builds the platform health payloads from CloudWatch, SQS and the store.

    Args:
        config: Deployment identity; defaults to reading the environment.
        metrics_gateway: Injectable CloudWatch gateway (the test seam).
        discovery: Injectable managed-queue discovery.
        function_discovery: Injectable tag-based Lambda/alarm discovery. Defaults to
            one sharing the queue discovery's tagging client.
        dlq_repository: Injectable failed-message store. Optional — pending counts
            are additive detail, and the page is still worth rendering without them.
        sqs_client: Injectable SQS client for live queue depths.
    """

    #: Most functions summed by one metric-math group. Four ``MetricStat`` queries per
    #: function plus four expressions must fit one call (450-query cap), so 100
    #: functions is 404 queries; a larger domain is split into several groups whose
    #: aggregates are summed here.
    MAX_FUNCTIONS_PER_GROUP = 100

    def __init__(
        self,
        *,
        config: ObservabilityConfig | None = None,
        metrics_gateway: CloudWatchMetricsGateway | None = None,
        discovery: QueueDiscovery | None = None,
        function_discovery: FunctionDiscovery | None = None,
        dlq_repository: Any = None,
        sqs_client: Any = None,
    ) -> None:
        self._config = config or ObservabilityConfig.from_env()
        self._metrics = metrics_gateway or CloudWatchMetricsGateway(region=self._config.region)
        self._discovery = discovery or QueueDiscovery(region=self._config.region)
        self._function_discovery = function_discovery
        self._dlq_repository = dlq_repository
        self._sqs = sqs_client

    def _functions(self) -> FunctionInventory:
        """Tag-discovered functions and alarms (cached five minutes; never raises)."""
        if self._function_discovery is None:
            self._function_discovery = FunctionDiscovery(
                region=self._config.region,
                tagging_client=self._discovery.tagging,
                excluded_domains=self._config.excluded_domains,
            )
        return self._function_discovery.inventory(name_prefix=self._config.name_prefix)

    def alarm_domain(self, alarm_name: str) -> str:
        """The timeline row an alarm belongs to, or ``""`` when it has none."""
        return self._functions().domain_for_alarm(alarm_name, name_prefix=self._config.name_prefix)

    #: How long one composition is reused, matching the metric gateway's own TTL.
    #:
    #: The gateway already made a second compose cheap on the CloudWatch side, but
    #: everything *around* the metric read ran again for every panel: the
    #: pending-count DynamoDB fan-out and the full scoring pass. One page load
    #: issues three requests over the same window — timeline, summary, metrics —
    #: and each re-derived a byte-identical composition. Within the TTL they now
    #: share one. The payload's ``observedAt`` keeps the staleness visible.
    COMPOSE_CACHE_TTL_SECONDS = 30

    _compose_cache: ClassVar[dict[tuple, tuple[float, ComposedHealth]]] = {}

    @property
    def config(self) -> ObservabilityConfig:
        return self._config

    @classmethod
    def clear_cache(cls) -> None:
        """Drop cached compositions (test hook / manual invalidation)."""
        cls._compose_cache.clear()

    # -----------------------------------------------------------------
    # Composition
    # -----------------------------------------------------------------

    def compose(
        self,
        window: str = DEFAULT_WINDOW,
        *,
        scope: ComposeScope = ComposeScope.FULL,
    ) -> ComposedHealth:
        """Score the requested scope across the window, reusing a fresh-enough result."""
        key = (self._config.name_prefix, window, scope)
        entry = type(self)._compose_cache.get(key)
        if entry is not None:
            cached_at, composed = entry
            if (time.monotonic() - cached_at) <= self.COMPOSE_CACHE_TTL_SECONDS:
                return composed
            type(self)._compose_cache.pop(key, None)

        composed = self._compose(window, scope)
        type(self)._compose_cache[key] = (time.monotonic(), composed)
        return composed

    def _compose(
        self,
        window: str,
        scope: ComposeScope = ComposeScope.FULL,
    ) -> ComposedHealth:
        """The uncached composition pass."""
        start, end, period = resolve_window(window)
        axis = bucket_axis(start, end, period)

        if scope is ComposeScope.API_ONLY:
            return self._compose_api_only(window, start, end, period, axis)

        inventory = self._discovery.inventory(name_prefix=self._config.name_prefix)
        functions = self._functions()

        domains = self._domain_list(inventory, functions)
        groups = self._build_query_groups(domains, inventory, functions, period)

        # Pending counts overlap the metric fetch instead of following it. They are a
        # DynamoDB fan-out and the metrics are a CloudWatch fan-out — different
        # services, neither needing the other's result — so in sequence the request
        # simply paid both. Measured on the deployed stack, the counts added ~0.5s to
        # the end of a composition the timeline was already waiting on, for a number
        # only the health payload renders.
        #
        # Kept inside the *shared* composition rather than moved to the health payload
        # alone, deliberately: splitting it would give timeline and health separate
        # cache entries and separate CloudWatch reads, which costs far more than the
        # 0.5s it saves. Overlapping gets the latency back without that.
        pending_future = _PENDING_LANE.submit(self._pending_counts, domains)

        # The function sets are part of the key: the same window read before and
        # after a deploy that re-attributed functions must not share an answer.
        results = self._metrics.fetch_grouped_cached(
            (
                "observability",
                "timeline",
                window,
                period,
                domains,
                tuple(functions.for_domain(domain) for domain in domains),
            ),
            groups,
            start,
            end,
        )

        try:
            pending_by_domain, pending_capped = pending_future.result()
        except Exception as exc:  # noqa: BLE001 - additive detail, never fatal
            logger.warning("Pending failed-message counts unavailable", extra={"error": str(exc)})
            pending_by_domain, pending_capped = {}, False

        rows: list[TimelineRow] = []
        bands_by_subject: dict[str, list[HealthBand]] = {}
        reported_by_subject: dict[str, list[bool]] = {}
        thresholds = thresholds_for_period(period)

        for domain in domains:
            series = self._series_for(domain, inventory, functions, results, period)
            row, bands = timeline_row(domain, series, axis, thresholds)
            rows.append(row)
            bands_by_subject[domain] = bands
            reported_by_subject[domain] = [series.reported_at(bucket) for bucket in axis]

        return ComposedHealth(
            window=window,
            period=period,
            start=start.isoformat().replace("+00:00", "Z"),
            end=end.isoformat().replace("+00:00", "Z"),
            axis=axis,
            rows=rows,
            platform=platform_row(
                bands_by_subject,
                axis,
                reported_by_subject=reported_by_subject,
                subject_id=PLATFORM_ROW_ID,
            ),
            inventory=inventory,
            functions=functions,
            results=results,
            pending_by_domain=pending_by_domain,
            pending_capped=pending_capped,
        )

    def _compose_api_only(
        self,
        window: str,
        start: Any,
        end: Any,
        period: int,
        axis: list[str],
    ) -> ComposedHealth:
        """Just the edge-level REST API series, for the panel that renders only those.

        Skips all three of the expensive phases rather than computing and discarding
        them: no ``tag:GetResources`` queue discovery, no per-domain or per-queue
        metric queries, and no pending-count fan-out into the failed-message store.
        Four queries in one ``GetMetricData`` call, which also keeps it under the
        SEARCH cap that forced the full sweep into two serial-ish calls.

        Returns a ``ComposedHealth`` with empty rows and an empty inventory. That is
        honest rather than lossy: ``api_payload`` reads only ``results``, and a caller
        that wanted bands would ask for :attr:`ComposeScope.FULL`. It does mean the
        band-bearing fields must not be read off this object — hence the separate
        cache key, so a ``FULL`` caller can never be handed this one.
        """
        queries = list(rest_api_queries(self._config.rest_api_name, period=period))
        results = (
            self._metrics.fetch_cached(
                ("observability", "api", window, period),
                queries,
                start,
                end,
            )
            if queries
            else {}
        )
        return ComposedHealth(
            window=window,
            period=period,
            start=start.isoformat().replace("+00:00", "Z"),
            end=end.isoformat().replace("+00:00", "Z"),
            axis=axis,
            results=results,
        )

    def _domain_list(
        self,
        inventory: QueueInventory,
        functions: FunctionInventory | None = None,
    ) -> tuple[str, ...]:
        """Configured domains, plus any domain that owns a queue or a tagged function.

        The union rather than any one alone. Configured-only would hide a queue or a
        function whose domain tag does not match the layer list — ``auth`` and
        ``websocket_transport`` have no domain layer but do run Lambdas that fail.
        Discovered-only would hide every configured domain that happens to be idle.
        Excluded domains (build plumbing) never become rows.
        """
        discovered = set(inventory.domains) | set(functions.domains if functions else ())
        excluded = set(self._config.excluded_domains)
        return tuple(sorted((set(self._config.domains) | discovered) - excluded))

    def _build_query_groups(
        self,
        domains: tuple[str, ...],
        inventory: QueueInventory,
        functions: FunctionInventory,
        period: int,
    ) -> list[list[dict[str, Any]]]:
        """Every metric query for one window, as groups that must share a call.

        Per domain, the Lambda signals come one of two ways:

        * **Tagged** (the normal path): per-function ``MetricStat`` queries for each
          function carrying the domain's ``medialake:domain`` tag, summed by
          metric-math expressions. Four per function plus four per group. The group
          must travel in one call, which ``fetch_grouped`` guarantees.
        * **Fallback**: the name SEARCH on ``{prefix}-{env}-{domain}``, for a domain
          with no tagged functions — the tagging API failed, or its stack predates
          the tag. Only partial (see :meth:`ObservabilityConfig.lambda_prefix`), but
          better than nothing during a rollout.

        Plus the domain health gauge per domain, three queries per queue and four for
        the REST API, each its own single-query group. At ~300 attributed functions
        the sweep is ~1,500 queries in four concurrent calls; see the gateway's
        ``MAX_QUERIES_PER_CALL`` and ``MAX_CONCURRENT_CALLS``.
        """
        groups: list[list[dict[str, Any]]] = []

        for domain in domains:
            names = functions.for_domain(domain)
            if names:
                for prefix, chunk in self._function_chunks(domain, names):
                    groups.append(lambda_function_set_queries(prefix, chunk, period=period))
            else:
                groups.append(
                    lambda_domain_queries(
                        _query_id(domain), self._config.lambda_prefix(domain), period=period
                    )
                )
            # The domain health gauge: one more query per domain, carrying the signals
            # CloudWatch does not measure by itself.
            groups.extend([q] for q in health_gauge_query(_query_id(domain), domain, period=period))

        for index, queue in enumerate(inventory.queues):
            groups.extend([q] for q in queue_queries(f"q{index}", queue.name, period=period))

        if self._config.rest_api_name:
            groups.extend([q] for q in rest_api_queries(self._config.rest_api_name, period=period))

        return groups

    def _function_chunks(
        self, domain: str, names: tuple[str, ...]
    ) -> list[tuple[str, tuple[str, ...]]]:
        """``(query_id_prefix, function_names)`` per metric-math group for a domain.

        The first chunk keeps the bare domain id, so a domain within one group reads
        exactly the ids the fallback SEARCH produces; further chunks get ``__c{n}``.
        """
        base = _query_id(domain)
        size = self.MAX_FUNCTIONS_PER_GROUP
        return [
            (base if index == 0 else f"{base}__c{index}", names[offset : offset + size])
            for index, offset in enumerate(range(0, len(names), size))
        ]

    def _lambda_points(
        self,
        results: dict[str, dict[str, list]],
        domain: str,
        functions: FunctionInventory,
        metric: str,
        aggregation: str = "sum",
    ) -> dict[str, float]:
        """One Lambda metric for a domain, combined across its function groups."""
        names = functions.for_domain(domain)
        prefixes = (
            [prefix for prefix, _ in self._function_chunks(domain, names)]
            if names
            else [_query_id(domain)]
        )
        points = self._metrics.points
        return aggregate_series(
            [points(results, f"{prefix}_{metric}") for prefix in prefixes], aggregation
        )

    def _series_for(
        self,
        domain: str,
        inventory: QueueInventory,
        functions: FunctionInventory,
        results: dict[str, dict[str, list]],
        period: int = 0,
    ) -> DomainSeries:
        """Assemble one domain's series, aggregating across its queues.

        Depths are summed and ages are maxed. Summing "oldest message age" across a
        domain's queues would be meaningless arithmetic; the worst queue is what
        determines whether the domain is behind.
        """
        points = self._metrics.points
        prefix = _query_id(domain)

        depth_series: list[dict[str, float]] = []
        age_series: list[dict[str, float]] = []
        dlq_series: list[dict[str, float]] = []

        for index, queue in enumerate(inventory.queues):
            if queue.domain != domain:
                continue
            queue_depth = points(results, f"q{index}_depth")
            if queue.is_dlq:
                dlq_series.append(queue_depth)
                # A dead-letter queue's own age is not a domain backlog signal: the
                # messages are already failed and the store holds them regardless.
                continue
            depth_series.append(queue_depth)
            age_series.append(points(results, f"q{index}_age"))

        # Every signal is clipped at the domain's creation, not only the Lambda
        # ones: queues and the health gauge are keyed by name too, and a previous
        # deployment's backlog would otherwise colour this one's early buckets.
        cutoff = functions.domain_created_at(domain)

        def clip(series: dict[str, float]) -> dict[str, float]:
            return clip_before(series, cutoff, period)

        return DomainSeries(
            health_rank=clip(points(results, f"{prefix}_health_rank")),
            errors=clip(self._lambda_points(results, domain, functions, "errors")),
            throttles=clip(self._lambda_points(results, domain, functions, "throttles")),
            invocations=clip(self._lambda_points(results, domain, functions, "invocations")),
            # Worst function wins, as within a single SEARCH.
            duration_p95_ms=clip(
                self._lambda_points(results, domain, functions, "duration_p95", "max")
            ),
            queue_depth=clip(aggregate_series(depth_series, "sum")),
            oldest_age_seconds=clip(aggregate_series(age_series, "max")),
            dlq_depth=clip(aggregate_series(dlq_series, "sum")),
        )

    def _pending_counts(self, domains: tuple[str, ...]) -> tuple[dict[str, int], bool]:
        """Pending failed-message counts per domain, capped, queried per domain.

        **Why per domain rather than one query.** Counting is bounded *per domain* so
        one noisy domain cannot consume a shared budget and report the rest as clean.
        GSI2 is partitioned by domain and spans every tenant, which is what
        ``list_by_domain`` uses — hence a query per domain, issued in parallel. (An
        earlier single ``collect`` over GSI1 counted only unattributed failures,
        because that index was then tenant-partitioned; it now spans tenants, but the
        per-domain bound is still the reason for this shape.)

        Degrades to empty on failure, per domain. The store being unavailable should
        not blank the whole health page — the CloudWatch half is still worth showing,
        and an absent count renders as absent rather than as zero.
        """
        if self._dlq_repository is None or not domains:
            return {}, False

        def count(domain: str) -> tuple[str, int, bool]:
            try:
                items = self._dlq_repository.collect(
                    domain=domain,
                    status="pending",
                    cap=MAX_PENDING_SCAN_PER_DOMAIN,
                )
            except Exception as exc:  # noqa: BLE001 - additive detail, never fatal
                logger.warning(
                    "Pending failed-message count unavailable",
                    extra={"domain": domain, "error": str(exc)},
                )
                return domain, 0, False
            return domain, len(items), len(items) >= MAX_PENDING_SCAN_PER_DOMAIN

        counts: dict[str, int] = {}
        capped = False
        for domain, total, hit_cap in _PENDING_COUNT_POOL.map(count, domains):
            if total:
                counts[domain] = total
            capped = capped or hit_cap
        return counts, capped

    # -----------------------------------------------------------------
    # Payloads
    # -----------------------------------------------------------------

    def timeline_payload(self, composed: ComposedHealth) -> dict[str, Any]:
        """The primary view: one row per domain plus the platform rollup on top."""
        rows = [composed.platform.to_dict()] if composed.platform else []
        rows.extend(row.to_dict() for row in composed.rows)
        return {
            "window": composed.window,
            "periodSeconds": composed.period,
            "start": composed.start,
            "end": composed.end,
            "buckets": composed.axis,
            "rows": rows,
            "observedAt": utc_iso(),
        }

    def current_payload(self, composed: ComposedHealth) -> dict[str, Any]:
        """The timeline's right edge as a summary, plus current issues.

        Derived from the same composition as the timeline rather than measured
        separately, so the summary and the timeline cannot disagree.
        """
        subjects = [
            {
                "id": row.id,
                "band": row.current.value,
                "issues": list(row.issues),
                "pendingFailures": composed.pending_by_domain.get(row.id, 0),
            }
            for row in composed.rows
        ]
        return {
            "band": composed.platform.current.value if composed.platform else HealthBand.UNKNOWN,
            "window": composed.window,
            "subjects": subjects,
            "pendingCapped": composed.pending_capped,
            "observedAt": utc_iso(),
        }

    def domain_payload(self, composed: ComposedHealth, domain: str) -> dict[str, Any] | None:
        """One domain's detail: band, issues, its queues, and its metric series."""
        row = composed.row(domain)
        if row is None:
            return None

        queues = composed.inventory.for_domain(domain)
        return {
            "domain": domain,
            "band": row.current.value,
            "issues": list(row.issues),
            "segments": [segment.to_dict() for segment in row.segments],
            "queues": [queue.to_dict() for queue in queues],
            "pendingFailures": composed.pending_by_domain.get(domain, 0),
            "series": self._domain_series_payload(composed, domain),
            "window": composed.window,
            "observedAt": utc_iso(),
        }

    def _domain_series_payload(self, composed: ComposedHealth, domain: str) -> list[dict[str, Any]]:
        """Chart-ready series for the supporting panels."""
        payload = self._metrics.series_payload

        cutoff = composed.functions.domain_created_at(domain)

        def series(metric: str, aggregation: str = "sum") -> dict[str, float]:
            return clip_before(
                self._lambda_points(
                    composed.results, domain, composed.functions, metric, aggregation
                ),
                cutoff,
                composed.period,
            )

        return [
            payload(
                "invocations",
                "Invocations",
                "Count",
                series("invocations"),
            ),
            payload("errors", "Errors", "Count", series("errors")),
            payload("throttles", "Throttles", "Count", series("throttles")),
            payload(
                "durationP95",
                "p95 duration",
                "Milliseconds",
                series("duration_p95", "max"),
            ),
        ]

    def api_payload(self, composed: ComposedHealth) -> list[dict[str, Any]]:
        """Edge-level REST API series (request count, 4XX, 5XX, p95 latency)."""
        points = self._metrics.points
        payload = self._metrics.series_payload
        return [
            payload("apiCount", "Requests", "Count", points(composed.results, "api_count")),
            payload("api4xx", "4XX", "Count", points(composed.results, "api_4xx")),
            payload("api5xx", "5XX", "Count", points(composed.results, "api_5xx")),
            payload(
                "apiLatencyP95",
                "p95 latency",
                "Milliseconds",
                points(composed.results, "api_latency_p95"),
            ),
        ]

    # -----------------------------------------------------------------
    # Per-service drill-down (bounded to one domain)
    # -----------------------------------------------------------------

    #: Per-window ceiling on how many functions/queues a service page charts.
    #:
    #: A generous headroom, not a real limit any domain approaches — it exists so a
    #: pathological domain (a hundred functions) cannot turn one page into a hundred
    #: chart series the browser has to lay out. Series past the cap are dropped with
    #: the busiest kept, since an operator scanning a service reads the loud ones.
    MAX_SERVICE_SERIES = 40

    def service_detail(self, domain: str, window: str = DEFAULT_WINDOW) -> dict[str, Any] | None:
        """Per-function and per-queue time series for ONE domain.

        The expensive drill-down, deliberately scoped to a single domain and served
        by its own endpoint rather than folded into the platform-wide compose: the
        shared sweep returns only four aggregate series per domain, and returning
        every function's series there would multiply the payload of every page load.

        The functions are the domain's tag-discovered set, read by exact name — five
        ``MetricStat`` queries each — so the page lists the same functions the
        timeline row counted. A domain with no tagged functions falls back to the
        name SEARCH, as the timeline does. Queues add two metrics each, fetched and
        cached separately.

        Returns ``None`` for a domain that is neither configured nor discovered —
        the same "unknown domain" contract as :meth:`domain_payload` — so the route
        can answer 404 rather than an empty page.
        """
        inventory = self._discovery.inventory(name_prefix=self._config.name_prefix)
        functions = self._functions()
        if domain not in self._domain_list(inventory, functions):
            return None

        start, end, period = resolve_window(window)
        names = functions.for_domain(domain)
        if names:
            by_metric = self._named_function_series(domain, names, window, start, end, period)
            # Each function clipped at its own creation: on the drill-down a chart is
            # one function, so its own predecessor is the only one to exclude.
            by_metric = {
                metric: {
                    name: clipped
                    for name, series in per_fn.items()
                    if (clipped := clip_before(series, functions.created_at(name), period))
                }
                for metric, per_fn in by_metric.items()
            }
        else:
            by_metric = self._searched_function_series(domain, window, start, end, period)

        queues = inventory.for_domain(domain)
        queue_series = self._service_queue_series(queues, window, start, end, period)
        cutoff = functions.domain_created_at(domain)
        for queue in queue_series:
            for chart in queue["series"]:
                chart["datapoints"] = [
                    point
                    for point in chart["datapoints"]
                    if clip_before({point["t"]: 0.0}, cutoff, period)
                ]

        return {
            "domain": domain,
            "window": window,
            "functions": self._service_function_payload(by_metric),
            "queues": queue_series,
            "observedAt": utc_iso(),
        }

    #: Drill-down metrics, as ``(payload_key, query_suffix, label, unit)``.
    _SERVICE_METRICS: ClassVar[tuple[tuple[str, str, str, str], ...]] = (
        ("invocations", "fn_invocations", "Invocations", "Count"),
        ("errors", "fn_errors", "Errors", "Count"),
        ("throttles", "fn_throttles", "Throttles", "Count"),
        ("durationP95", "fn_duration_p95", "p95 duration", "Milliseconds"),
        ("concurrency", "fn_concurrency", "Concurrency", "Count"),
    )

    def _named_function_series(
        self,
        domain: str,
        names: tuple[str, ...],
        window: str,
        start: Any,
        end: Any,
        period: int,
    ) -> dict[str, dict[str, dict[str, float]]]:
        """``{metric: {function: points}}`` for an explicit, tag-discovered set."""
        prefix = _query_id(domain)
        results = self._metrics.fetch_cached(
            ("observability", "service-fn-tagged", domain, names, window, period),
            lambda_named_function_queries(prefix, names, period=period),
            start,
            end,
        )
        points = self._metrics.points
        return {
            metric: {
                name: series
                for index, name in enumerate(names)
                if (series := points(results, f"{prefix}_f{index}_{suffix}"))
            }
            for metric, suffix, _, _ in self._SERVICE_METRICS
        }

    def _searched_function_series(
        self,
        domain: str,
        window: str,
        start: Any,
        end: Any,
        period: int,
    ) -> dict[str, dict[str, dict[str, float]]]:
        """``{metric: {function: points}}`` from the name SEARCH fan-out (fallback).

        Empty point-maps are dropped: a SEARCH that matched nothing comes back as a
        single dataless result whose label defaults to the query id, and that id is
        not a function name.
        """
        prefix = _query_id(domain)
        labeled = self._metrics.fetch_labeled_cached(
            ("observability", "service-fn", self._config.name_prefix, domain, window, period),
            lambda_function_queries(prefix, self._config.lambda_prefix(domain), period=period),
            start,
            end,
        )
        labeled_points = self._metrics.labeled_points
        return {
            metric: {
                name: series
                for name, series in labeled_points(labeled, f"{prefix}_{suffix}").items()
                if series
            }
            for metric, suffix, _, _ in self._SERVICE_METRICS
        }

    def _service_function_payload(
        self, by_metric: dict[str, dict[str, dict[str, float]]]
    ) -> list[dict[str, Any]]:
        """One entry per function, each carrying its five metric series.

        Pivoted from metric-major (how CloudWatch returns it) to function-major (how
        the page reads it — one card per function). The pivot happens here rather
        than in the client so the wire shape matches the render and the browser is
        not re-grouping on every draw. A function that only ever errored still
        appears, rather than being hidden because it had no invocations line.
        """
        payload = self._metrics.series_payload
        function_names = sorted({name for series in by_metric.values() for name in series})

        # Busiest first, so the cap (if ever hit) drops the quiet tail rather than an
        # alphabetical slice, and the loud functions lead the list regardless.
        def total_invocations(name: str) -> float:
            return sum(by_metric["invocations"].get(name, {}).values())

        function_names.sort(key=total_invocations, reverse=True)

        return [
            {
                "function": name,
                "series": [
                    payload(metric, label, unit, by_metric[metric].get(name, {}))
                    for metric, _, label, unit in self._SERVICE_METRICS
                ],
            }
            for name in function_names[: self.MAX_SERVICE_SERIES]
        ]

    def _service_queue_series(
        self,
        queues: tuple[ManagedQueue, ...],
        window: str,
        start: Any,
        end: Any,
        period: int,
    ) -> list[dict[str, Any]]:
        """Depth-over-time and oldest-age-over-time per queue for one domain.

        The platform queue table shows point-in-time live depth; this shows the
        *history* over the window, which is what says whether a backlog is draining
        or growing — the question a single number cannot answer.
        """
        if not queues:
            return []

        payload = self._metrics.series_payload
        points = self._metrics.points

        # Only the two metrics this view charts. ``queue_queries`` also builds an
        # in-flight query, and GetMetricData is billed per metric *requested* — so
        # taking the whole builder's output would pay for a series nothing reads, once
        # per queue on every service page load. Filtered rather than adding a flag to
        # the shared builder, which is the pattern ``_oldest_ages`` already uses.
        wanted = ("_depth", "_age")
        queries: list[dict[str, Any]] = [
            query
            for index, queue in enumerate(queues)
            for query in queue_queries(f"sq{index}", queue.name, period=period)
            if query["Id"].endswith(wanted)
        ]

        results = self._metrics.fetch_cached(
            ("observability", "service-queue", tuple(q.name for q in queues), window, period),
            queries,
            start,
            end,
        )

        series: list[dict[str, Any]] = []
        for index, queue in enumerate(queues):
            series.append(
                {
                    "name": queue.name,
                    "role": queue.role,
                    # Lets the drill-down pair a dead-letter queue with the queue it serves.
                    "replayTarget": queue.replay_target,
                    "series": [
                        payload("depth", "Depth", "Count", points(results, f"sq{index}_depth")),
                        payload(
                            "oldestAge",
                            "Oldest message age",
                            "Seconds",
                            points(results, f"sq{index}_age"),
                        ),
                    ],
                }
            )
        return series

    # -----------------------------------------------------------------
    # Queues
    # -----------------------------------------------------------------

    def queues_payload(self) -> dict[str, Any]:
        """Every managed queue with its live depth.

        Live depth via ``GetQueueAttributes`` rather than the CloudWatch value used
        by the timeline. SQS publishes queue metrics on a delay of minutes, which is
        the right resolution for a historical band and the wrong one for an operator
        deciding whether a backlog is draining right now. SQS has no batch form of
        this call, so the reads are issued in parallel and bounded.

        Depth and age are collected concurrently. They hit different services — SQS
        for live depth, CloudWatch for published age — and neither needs the other's
        result, so running them in sequence simply added a ~0.9s ``GetMetricData``
        onto the end of the depth fan-out for no reason.
        """
        inventory = self._discovery.inventory(name_prefix=self._config.name_prefix)

        age_future = _QUEUE_AGE_LANE.submit(self._oldest_ages, inventory)
        depths = self._live_depths(inventory.queues)
        try:
            ages = age_future.result()
        except Exception as exc:  # noqa: BLE001 - age is additive, depth is the answer
            logger.warning("Oldest-message ages unavailable", extra={"error": str(exc)})
            ages = {}

        queues = []
        for queue in inventory.queues:
            attributes = depths.get(queue.arn) or {}
            queues.append(
                {
                    **queue.to_dict(),
                    "depth": attributes.get("depth"),
                    "inFlight": attributes.get("inFlight"),
                    "oldestMessageAgeSeconds": ages.get(queue.arn),
                }
            )
        return {"queues": queues, "observedAt": utc_iso()}

    def _oldest_ages(self, inventory: QueueInventory) -> dict[str, float | None]:
        """Oldest-message age per queue, from CloudWatch.

        ``ApproximateAgeOfOldestMessage`` is a published metric, not a queue
        attribute — ``GetQueueAttributes`` cannot return it — so age necessarily
        lags depth by a few minutes on this table. That asymmetry is worth the
        column: "how far behind are we" is the question a depth number alone cannot
        answer, since a queue holding ten messages for an hour and one holding ten
        for a second look identical by depth.
        """
        if not inventory.queues:
            return {}

        period = 300
        start, end, period = resolve_time_range("1h", period)
        queries = [
            query
            for index, queue in enumerate(inventory.queues)
            for query in queue_queries(f"a{index}", queue.name, period=period, include_age=True)
            if query["Id"].endswith("_age")
        ]
        results = self._metrics.fetch_cached(
            ("observability", "queue-age", tuple(q.name for q in inventory.queues)),
            queries,
            start,
            end,
        )

        ages: dict[str, float | None] = {}
        for index, queue in enumerate(inventory.queues):
            points = self._metrics.points(results, f"a{index}_age")
            ages[queue.arn] = points[max(points)] if points else None
        return ages

    def _live_depths(self, queues: tuple[ManagedQueue, ...]) -> dict[str, dict[str, int | None]]:
        """Parallel ``GetQueueAttributes`` for every queue, degrading per queue.

        A queue that fails to read yields ``None`` rather than ``0``, so the table
        shows "unknown" for that row instead of asserting an empty queue — the
        difference between "nothing is waiting" and "we could not tell" matters most
        during the incident when the call is failing.
        """
        if not queues:
            return {}

        client = self._sqs
        if client is None:
            import boto3

            client = self._sqs = boto3.client("sqs", region_name=self._config.region)

        def read(queue: ManagedQueue) -> tuple[str, dict[str, int | None]]:
            try:
                response = client.get_queue_attributes(
                    QueueUrl=queue_url_from_arn(queue.arn),
                    AttributeNames=[
                        "ApproximateNumberOfMessages",
                        "ApproximateNumberOfMessagesNotVisible",
                    ],
                )
                attributes = response.get("Attributes", {})
                return queue.arn, {
                    "depth": int(attributes.get("ApproximateNumberOfMessages", 0)),
                    "inFlight": int(attributes.get("ApproximateNumberOfMessagesNotVisible", 0)),
                }
            except Exception as exc:  # noqa: BLE001 - one queue must not fail the table
                logger.warning(
                    "Could not read live queue depth",
                    extra={"queue": queue.name, "error": str(exc)},
                )
                return queue.arn, {"depth": None, "inFlight": None}

        # SQS has no batch form of this call, so width is the only lever: at ~80
        # queues, ten workers meant eight serial rounds and most of this
        # endpoint's latency.
        with ThreadPoolExecutor(max_workers=min(20, len(queues))) as pool:
            return dict(pool.map(read, queues))
