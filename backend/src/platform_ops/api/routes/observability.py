"""Platform health read API — the timeline and everything brushed to it.

Five reads, all gated on ``platform.observability:read``, plus one operator-
triggered self-test that is a POST because it makes real calls into a domain's
dependencies.

**Every GET is a read.** The endpoint this replaces —
``connectors/api/routes/manage_health.py`` — wrote a computed health band to
DynamoDB as a side effect of being queried, which meant loading a dashboard
mutated the data the dashboard displayed, and two operators refreshing at once
raced. Nothing here writes.

**The timeline and the summary come from one composition.** ``/timeline`` and
``/health`` are two projections of a single :class:`~services.health_service.ComposedHealth`,
not two independent measurements. That is deliberate: they are rendered on the same
screen, and if the summary card and the right-hand edge of the timeline were
computed separately they would eventually disagree — during an incident, which is
the only time anyone is looking at both.

**No polling.** These endpoints are hit on load, on window change, and when an
operator presses refresh. The 30-second cache in the metrics gateway makes a
refresh press nearly free, and ``observedAt`` is returned on every payload so
staleness is visible rather than assumed. Page-load auto-refresh was rejected: it
turns an idle open tab into a permanent CloudWatch bill for data nobody is reading.

**No return annotations on the route functions, deliberately.** The resolver in
``handler.py`` is built with ``enable_validation=True``, which makes Powertools
validate the *response* against the route's return annotation. These routes return
``json_response(...)``, which is a Powertools ``Response`` whose ``body`` is a JSON
*string* — so an annotation of ``-> dict[str, Any]`` fails validation and Powertools
answers ``422 {"detail": [{"loc": ["response"], "type": "dict_type"}]}`` *after* the
handler has already done all its work.

Every route in this module carried that annotation, so the entire observability
surface returned 422 on a real deployment while every unit test passed: the tests
called the service layer directly and never went through the resolver. Annotating
``-> Response`` is not the fix either — it breaks Powertools' OpenAPI schema
generation (see the note in ``collections/api/handler.py``). Unannotated is the
pattern the sibling route modules already use. ``tests/api/test_route_responses.py``
now drives every route through the resolver, which is the check that was missing.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.time_range import RangeError, is_custom_window, parse_range_params, resolve_window
from handler import app, metrics, tracer
from infra.dlq_events_repository import DlqEventsRepository
from infra.health_snapshot_repository import HealthSnapshotRepository
from services.deploy_markers import MarkerService
from services.health_service import ComposeScope, HealthComposer
from services.selftest import run_domain_selftest
from services.snapshot_cache import (
    SNAPSHOT_KIND_ALARM_MARKERS,
    SNAPSHOT_KIND_DEPLOY_MARKERS,
    SNAPSHOT_KIND_HEALTH,
    SNAPSHOT_KIND_MARKERS,
    SNAPSHOT_KIND_TIMELINE,
    SnapshotCache,
)

from auth import require_observability_access
from shared_utilities import json_response
from shared_utilities.exceptions import NotFoundError
from shared_utilities.metrics_gateway import DEFAULT_WINDOW, WINDOW_SECONDS
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_composer: HealthComposer | None = None
_markers: MarkerService | None = None
_snapshot_cache: SnapshotCache | None = None

#: Markers are served by their own endpoint rather than inside the timeline payload.
#:
#: They used to be collected in a background lane while the timeline composed, with a
#: five-second budget to land before the response went out. Measured against the
#: deployed stack, that budget was not merely tight — it was being *missed*: marker
#: collection finished at 10.87s against a 10.76s deadline, so the timeline paid two
#: seconds of pure waiting and then rendered unmarked anyway. The cost was structural,
#: not incidental. ``DescribeStackEvents`` is throttled account-wide, so a deployment
#: with dozens of stacks that changed inside the window produces a call per stack, and
#: four of them were observed stalling for 2.5–3.7 seconds each in client-side
#: adaptive backoff.
#:
#: Two reads on one request also meant the slower one set the floor for the faster
#: one. Split, the bands return as soon as they are composed and the annotations
#: arrive in their own request, which the client overlays when it resolves. Nothing
#: waits on CloudFormation to see the bands, and the marker request is free to take
#: the time CloudFormation makes it take — while staying inside a live invocation
#: rather than a post-response thread that container freezing may never resume.


def _health() -> HealthComposer:
    """Lazily built so importing this module does not require the environment.

    The repository is optional on purpose: pending failed-message counts are
    additive detail on the health payload, and a missing ``DLQ_EVENTS_TABLE`` should
    degrade that one number rather than take the health page down with it.
    """
    global _composer
    if _composer is None:
        table = os.environ.get("DLQ_EVENTS_TABLE")
        _composer = HealthComposer(
            dlq_repository=DlqEventsRepository(table) if table else None,
        )
    return _composer


def _marker_service() -> MarkerService:
    global _markers
    if _markers is None:
        composer = _health()
        config = composer.config
        _markers = MarkerService(
            resource_prefix=config.resource_prefix,
            environment=config.environment,
            region=config.region,
            # Alarm markers link to the service row whose tag they carry.
            alarm_subject=composer.alarm_domain,
        )
    return _markers


def _snapshots() -> SnapshotCache:
    """The cross-container payload cache, or a transparent pass-through without one.

    Optional in the same way the failed-message store is: an unset
    ``HEALTH_SNAPSHOT_TABLE`` degrades to composing on every request, which is the
    behaviour that shipped before the store existed. It must never be a hard
    dependency of rendering the page.
    """
    global _snapshot_cache
    if _snapshot_cache is None:
        table = os.environ.get("HEALTH_SNAPSHOT_TABLE")
        _snapshot_cache = SnapshotCache(
            HealthSnapshotRepository(table) if table else None,
        )
    return _snapshot_cache


def _window() -> str:
    """The requested window: a label, or an explicit ``from``/``to`` range.

    Rejected rather than silently defaulted. ``resolve_time_range`` falls back to
    the default for an unknown label, which is right for a stale bookmark, but an
    API that accepts ``?window=3y`` and answers with 24 hours of data without
    saying so is lying to its caller.

    ``from``/``to`` (ISO-8601 or epoch seconds) take precedence over ``window``
    and come back as a ``range:<start>-<end>`` key — the brush-to-zoom path, which
    picks a finer bucket period for a narrower span (see ``domain.time_range``).
    """
    try:
        custom = parse_range_params(
            app.current_event.get_query_string_value("from"),
            app.current_event.get_query_string_value("to"),
        )
    except RangeError as error:
        raise BadRequestError(str(error)) from error
    if custom is not None:
        return custom
    requested = app.current_event.get_query_string_value("window", DEFAULT_WINDOW)
    if requested not in WINDOW_SECONDS:
        supported = ", ".join(sorted(WINDOW_SECONDS))
        raise BadRequestError(f"window must be one of: {supported}")
    return requested


#: How long stored deploy markers are served without revalidating. Deploy history
#: only grows when a stack deploys, and a refresh walks CloudFormation event history
#: — the slowest read on the page — so five minutes rather than health's thirty
#: seconds. Stale-while-revalidate still applies beyond it, so an expired entry is
#: returned at once while one request refreshes it.
DEPLOY_MARKERS_FRESH_SECONDS = 300

#: ``?kind=`` values for ``GET /markers``. Absent means both, for older clients.
_MARKER_KINDS = {"alarm", "deploy"}


def _snapshot_or_live(kind: str, window: str, compute, *, fresh_seconds: float | None = None):
    """The persisted snapshot for a window label; a live compute for a custom range.

    Snapshots exist so the five labels the page opens on are served warm. A zoomed
    range is ad hoc — persisting every one would fill the table with entries nobody
    reads twice — so it composes live, still behind the in-memory compose cache.
    """
    if is_custom_window(window):
        return compute()
    return _snapshots().get_or_compute(kind, window, compute, fresh_seconds=fresh_seconds)


# ---------------------------------------------------------------------------
# Timeline — the primary view
# ---------------------------------------------------------------------------


@app.get("/platform/observability/timeline")
@tracer.capture_method
def get_timeline():
    """Bands per domain per bucket.

    Deploy and alarm markers are served by ``GET /markers`` (see the module note
    above); the ``markers`` key is kept as an empty list for contract stability.
    """
    require_observability_access()
    window = _window()

    def build() -> dict:
        payload = _health().timeline_payload(_health().compose(window))
        # Retained as an empty list rather than dropped from the payload. The key is
        # part of the response contract, and a client that reads ``markers`` should
        # find an empty collection meaning "none delivered here" instead of an absent
        # field it has to special-case. ``GET /markers`` is where they now come from.
        payload["markers"] = []
        return payload

    payload = _snapshot_or_live(SNAPSHOT_KIND_TIMELINE, window, build)

    metrics.add_metric(name="ObservabilityTimelineRead", unit=MetricUnit.Count, value=1)
    return json_response(data=payload, convert_case=False)


# ---------------------------------------------------------------------------
# Deploy and alarm markers — annotations for the timeline, fetched separately
# ---------------------------------------------------------------------------


@app.get("/platform/observability/markers")
@tracer.capture_method
def get_markers():
    """Deploy and alarm markers for the window, on their own request.

    Separate from the timeline because the two have incompatible latency profiles:
    bands come from one batched CloudWatch call, markers from a throttled
    per-stack CloudFormation history walk. Sharing a request meant the slow read set
    the floor for the fast one; the module comment above records the measurements.

    Vertical alignment — the whole point of the marker layer — is preserved because
    both requests resolve the same ``window`` through the same
    :func:`resolve_time_range`, so the markers land on the axis the bands drew. The
    client overlays them when this resolves; until then the bands are already useful.

    ``?kind=alarm`` or ``?kind=deploy`` returns one kind. The client asks for them
    separately: alarms are one sub-second CloudWatch call, while deploys walk each
    changed stack's CloudFormation history, and served together the alarms waited
    ~10 seconds behind the deploys on a busy day.
    """
    require_observability_access()
    window = _window()
    kind = app.current_event.get_query_string_value("kind") or ""
    if kind and kind not in _MARKER_KINDS:
        raise BadRequestError(f"kind must be one of: {', '.join(sorted(_MARKER_KINDS))}")

    service = _marker_service()
    read = {
        "alarm": service.alarm_markers,
        "deploy": service.deploy_markers,
        "": service.markers,
    }[kind]

    def build() -> dict:
        start, end, _ = resolve_window(window)
        return {
            "window": window,
            "kind": kind or "all",
            "markers": [marker.to_dict() for marker in read(start, end)],
            "observedAt": utc_iso(),
        }

    snapshot_kind = {
        "alarm": SNAPSHOT_KIND_ALARM_MARKERS,
        "deploy": SNAPSHOT_KIND_DEPLOY_MARKERS,
        "": SNAPSHOT_KIND_MARKERS,
    }[kind]
    payload = _snapshot_or_live(
        snapshot_kind,
        window,
        build,
        fresh_seconds=DEPLOY_MARKERS_FRESH_SECONDS if kind == "deploy" else None,
    )

    metrics.add_metric(name="ObservabilityMarkersRead", unit=MetricUnit.Count, value=1)
    return json_response(data=payload, convert_case=False)


# ---------------------------------------------------------------------------
# Current health
# ---------------------------------------------------------------------------


@app.get("/platform/observability/health")
@tracer.capture_method
def get_current_health():
    """Current band per domain with the issues that produced it."""
    require_observability_access()
    window = _window()

    payload = _snapshot_or_live(
        SNAPSHOT_KIND_HEALTH,
        window,
        lambda: _health().current_payload(_health().compose(window)),
    )

    metrics.add_metric(name="ObservabilityHealthRead", unit=MetricUnit.Count, value=1)
    return json_response(data=payload, convert_case=False)


@app.get("/platform/observability/health/<domain>")
@tracer.capture_method
def get_domain_health(domain: str):
    """One domain's signals, queues, issues and series."""
    require_observability_access()
    composed = _health().compose(_window())
    payload = _health().domain_payload(composed, domain)
    if payload is None:
        raise NotFoundError(f"Unknown domain: {domain}")
    metrics.add_metric(name="ObservabilityDomainRead", unit=MetricUnit.Count, value=1)
    return json_response(data=payload, convert_case=False)


@app.get("/platform/observability/service/<domain>")
@tracer.capture_method
def get_service_detail(domain: str):
    """Per-function and per-queue time series for one domain — the service page.

    Scoped to a single domain and served by its own endpoint rather than folded into
    the platform-wide compose: the shared sweep uses four aggregate SEARCH
    expressions per domain to stay under CloudWatch's 100-SEARCH cap across every
    domain, and a per-function expansion there would fan every function out on every
    page load. Here the fan-out is one domain's five SEARCH expressions plus two
    metrics per queue, fetched (and cached) as two ``GetMetricData`` calls.
    """
    require_observability_access()
    payload = _health().service_detail(domain, _window())
    if payload is None:
        raise NotFoundError(f"Unknown domain: {domain}")
    metrics.add_metric(name="ObservabilityServiceRead", unit=MetricUnit.Count, value=1)
    return json_response(data=payload, convert_case=False)


# ---------------------------------------------------------------------------
# Metrics + queues
# ---------------------------------------------------------------------------


@app.get("/platform/observability/metrics")
@tracer.capture_method
def get_metrics():
    """Chart series for the supporting panels, brushed to the same window.

    With no ``domain`` the edge-level REST API series are returned, since "is the
    platform serving requests" is the platform-scoped equivalent of a domain's
    invocation count.
    """
    require_observability_access()
    window = _window()
    domain = app.current_event.get_query_string_value("domain")

    # Scoped on purpose. Without a domain this endpoint renders four edge-level REST
    # API series, and it used to compose the entire platform to produce them —
    # every domain's SEARCH expressions and every queue's metrics, fetched, scored
    # into bands, then dropped. A domain *does* need the full composition, and asks
    # for it, which also keeps it sharing the timeline's cache entry.
    if domain:
        composed = _health().compose(window)
        payload = _health().domain_payload(composed, domain)
        if payload is None:
            raise NotFoundError(f"Unknown domain: {domain}")
        series = payload["series"]
    else:
        composed = _health().compose(window, scope=ComposeScope.API_ONLY)
        series = _health().api_payload(composed)

    metrics.add_metric(name="ObservabilityMetricsRead", unit=MetricUnit.Count, value=1)
    return json_response(
        data={
            "window": window,
            "domain": domain or "",
            "series": series,
            "observedAt": composed.end,
        },
        convert_case=False,
    )


@app.get("/platform/observability/queues")
@tracer.capture_method
def get_queues():
    """Every managed queue and dead-letter queue with live depth and oldest age."""
    require_observability_access()
    metrics.add_metric(name="ObservabilityQueuesRead", unit=MetricUnit.Count, value=1)
    return json_response(data=_health().queues_payload(), convert_case=False)


# ---------------------------------------------------------------------------
# Operator-triggered self-test
# ---------------------------------------------------------------------------


@app.post("/platform/observability/selftest/<domain>")
@tracer.capture_method
def run_selftest(domain: str):
    """Run a domain's deep dependency check on demand.

    A POST, and never fired on page load. The check makes real calls into the
    domain's dependencies, so it is the one thing on this surface with a cost per
    invocation — automatic on-load execution would turn an open tab into a load
    generator against every domain at once.

    This is also the only way to distinguish an idle domain from a broken deploy: a
    Lambda with zero invocations and zero errors is invisible to CloudWatch, and the
    self-test is what proves its imports resolved, its layers attached, and its
    handler returns.
    """
    ctx = require_observability_access()

    if domain not in _health().config.domains:
        raise NotFoundError(f"Unknown domain: {domain}")

    metrics.add_metric(name="ObservabilitySelfTestRun", unit=MetricUnit.Count, value=1)
    return json_response(
        data=run_domain_selftest(domain, tenant_id=ctx.tenant_id),
        convert_case=False,
    )
