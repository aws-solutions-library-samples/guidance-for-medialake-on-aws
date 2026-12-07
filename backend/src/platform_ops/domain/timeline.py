"""Reconstruct per-domain health bands over a shared time axis. Pure, no AWS.

This is the computation behind the band timeline — the primary view. It answers
"what was each domain's health in each five-minute bucket of the last day", which
is a different question from "what is each domain's health now" and cannot be
answered by storing the latter.

**Why health is computed retroactively rather than recorded.** A stored
snapshot can only ever tell you about the moments something happened to be
running, and it makes the timeline's resolution a property of a poller's schedule.
CloudWatch already retains the underlying metrics, so replaying
:func:`shared_utilities.health.compute_health` over historical buckets yields a
timeline that is consistent with "now" by construction — the same function scores
both. It also means the window can be widened after the fact, which a snapshot
table can never do for time it did not observe.

**Idle is reported as unknown, deliberately.** A bucket in which a domain
published no metric datapoint scores ``unknown``, not ``healthy``. A Lambda with
zero invocations and zero errors is genuinely indistinguishable from a broken
deploy by metrics alone — that is the exact gap the operator-triggered self-test
exists to close. Colouring it green would be inventing evidence, and it is the
specific failure this vocabulary was introduced to stop. The consequence is that
quiet domains render grey rather than green, which is honest: nothing has proven
they work.

**Non-reporting domains are excluded from the platform rollup**, rather than
dragging it to ``unknown``. Worst-rank-wins over 22 domains where several are
always idle would pin the platform row to ``unknown`` permanently and make it
useless. A bucket with no reporting domain at all is still ``unknown``, matching
:func:`shared_utilities.health.rollup_subjects`. Lifecycle is deliberately *not*
used to express this: a domain is not "paused" because it had a quiet five
minutes, and overloading lifecycle would corrupt a field that means something
else.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from shared_utilities.health import (
    BAND_RANK,
    DEFAULT_THRESHOLDS,
    HealthBand,
    HealthIssue,
    HealthResult,
    HealthSignals,
    HealthThresholds,
    compute_health,
    worst_band,
)

__all__ = [
    "ERROR_COUNT_REFERENCE_PERIOD_SECONDS",
    "MS_PER_SECOND",
    "BandSegment",
    "DomainSeries",
    "TimelineRow",
    "align_down",
    "band_from_rank",
    "bucket_axis",
    "collapse_segments",
    "platform_row",
    "reported_band_issues",
    "signals_at",
    "thresholds_for_period",
    "timeline_row",
]

#: CloudWatch reports ``AWS/Lambda`` ``Duration`` in milliseconds;
#: :class:`~shared_utilities.health.HealthSignals` expects seconds. Converting in
#: one named place stops a 250 ms p95 from being scored as a 250-second one.
MS_PER_SECOND = 1000.0

#: The bucket width ``HealthThresholds.error_count_error`` is expressed against. It
#: matches the per-function Lambda alarm period (``SERVICE_ALARM_PERIOD_SECONDS``),
#: so at the default 5-minute bucket a row turns red at the same count that pages.
ERROR_COUNT_REFERENCE_PERIOD_SECONDS = 300


def thresholds_for_period(
    period: int,
    base: HealthThresholds = DEFAULT_THRESHOLDS,
) -> HealthThresholds:
    """Scale the absolute error-count threshold to the bucket width.

    A count threshold is a rate in disguise: "more than 5 errors" means something
    different in a 1-minute bucket than in a 6-hour one. Without scaling, the 7d and
    30d windows (hour and six-hour buckets) would turn red on a handful of errors
    spread across hours, and the 1h window (minute buckets) would almost never
    reach it. Scaled proportionally and floored at 1, so it can never become a
    "zero errors is an error" threshold. ``error_count_degraded`` is not scaled:
    any error at all is worth a warning regardless of bucket width.
    """
    if base.error_count_error is None or period <= 0:
        return base
    scaled = max(1, round(base.error_count_error * period / ERROR_COUNT_REFERENCE_PERIOD_SECONDS))
    return base.with_overrides(error_count_error=scaled)


def align_down(epoch_seconds: int, period: int) -> int:
    """Floor an epoch timestamp to a multiple of ``period``.

    CloudWatch aligns datapoints to epoch multiples of the period, so an axis
    generated from an arbitrary window start would be offset from the data and
    every lookup would miss. Aligning the axis the same way CloudWatch aligns the
    data is what makes a dict lookup by timestamp work at all.
    """
    if period <= 0:
        return epoch_seconds
    return (epoch_seconds // period) * period


def bucket_axis(start: datetime, end: datetime, period: int) -> list[str]:
    """Every bucket timestamp in ``[start, end)`` as ISO-8601 UTC strings.

    Generated arithmetically rather than derived from the timestamps CloudWatch
    returned. A domain that published nothing at all would contribute no
    timestamps, so a data-derived axis would silently shorten the window — or
    vanish entirely for an idle platform — instead of showing a full window of
    ``unknown``, which is the answer that is actually true.
    """
    if period <= 0 or end <= start:
        return []

    first = align_down(int(start.timestamp()), period)
    last = int(end.timestamp())
    return [
        datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")
        for ts in range(first, last, period)
    ]


@dataclass(slots=True)
class DomainSeries:
    """One domain's raw metric series, each a ``{iso_timestamp: value}`` map.

    These are the values as CloudWatch returned them — counts summed and gauges
    maxed across the domain's functions and queues by the caller. Scoring happens
    in :func:`signals_at`, so this stays a transport shape with no policy in it.

    ``duration_p95_ms`` keeps its CloudWatch unit in the field name so the
    conversion in :func:`signals_at` is impossible to overlook.
    """

    errors: dict[str, float] = field(default_factory=dict)
    throttles: dict[str, float] = field(default_factory=dict)
    invocations: dict[str, float] = field(default_factory=dict)
    duration_p95_ms: dict[str, float] = field(default_factory=dict)
    queue_depth: dict[str, float] = field(default_factory=dict)
    oldest_age_seconds: dict[str, float] = field(default_factory=dict)
    dlq_depth: dict[str, float] = field(default_factory=dict)
    #: Worst band RANK reported by the domain's health gauge, per bucket. This
    #: is the channel for signals CloudWatch does not measure on its own — an
    #: OpenSearch colour, a Neptune round trip, a cross-account satellite probe.
    #: Rank rather than the band's name because CloudWatch can only aggregate
    #: numbers; see :mod:`shared_utilities.health_gauge`.
    health_rank: dict[str, float] = field(default_factory=dict)

    def reported_at(self, bucket: str) -> bool:
        """Whether any signal produced a datapoint in this bucket.

        Presence of a *key*, not a non-zero value: CloudWatch omits buckets it has
        no data for, so a present zero is a measurement ("nothing went wrong") and
        an absent key is an absence of evidence. Collapsing the two is how a
        service that stopped reporting starts looking healthy.
        """
        return any(
            bucket in series
            for series in (
                self.invocations,
                self.errors,
                self.throttles,
                self.queue_depth,
                self.oldest_age_seconds,
                self.dlq_depth,
                # Included so a domain whose ONLY signal is the health gauge counts
                # as reporting. Otherwise a service that is down but idle — exactly
                # the case the gauge exists for — would still be scored `unknown`
                # for want of a metric, and the gauge would change nothing.
                self.health_rank,
            )
        )


def signals_at(series: DomainSeries, bucket: str) -> HealthSignals:
    """Build the scoring inputs for one domain in one bucket.

    Error *rate* rather than error count, because a domain's acceptable absolute
    error count scales with its traffic and a threshold in absolute terms would
    either page on a busy domain's noise or miss a quiet domain's total failure.
    With no invocations the rate is left at zero and the bucket is unreported
    anyway, so a divide-by-zero cannot produce a fabricated 100% failure.
    """
    if not series.reported_at(bucket):
        return HealthSignals(reported=False)

    invocations = series.invocations.get(bucket, 0.0)
    errors = series.errors.get(bucket, 0.0)
    error_rate = (errors / invocations) if invocations > 0 else 0.0

    p95_ms = series.duration_p95_ms.get(bucket)

    return HealthSignals(
        reported=True,
        queue_depth=int(series.queue_depth.get(bucket, 0.0)),
        oldest_message_age_seconds=series.oldest_age_seconds.get(bucket, 0.0),
        dlq_depth=int(series.dlq_depth.get(bucket, 0.0)),
        error_rate=error_rate,
        error_count=int(errors),
        throttle_count=int(series.throttles.get(bucket, 0.0)),
        p95_duration_seconds=(p95_ms / MS_PER_SECOND) if p95_ms is not None else None,
        extra_issues=reported_band_issues(series, bucket),
    )


def band_from_rank(rank: float) -> HealthBand:
    """Invert :data:`~shared_utilities.health.BAND_RANK`.

    Rounded rather than truncated, and clamped to the valid range. CloudWatch
    returns a float, and a ``Maximum`` over a period can only ever be one of the
    four integers this module publishes — but an out-of-range value must resolve to
    ``unknown`` rather than raising or silently reading as ``healthy``, because a
    corrupt gauge is an absence of evidence, not good news.
    """
    index = int(round(rank))
    for band, band_rank in BAND_RANK.items():
        if band_rank == index:
            return band
    return HealthBand.UNKNOWN


def reported_band_issues(series: DomainSeries, bucket: str) -> tuple[HealthIssue, ...]:
    """The domain health gauge's band for one bucket, as an issue so worst-band-wins applies.

    Returned as an issue rather than assigned as the band directly so the gauge
    competes with the metric-derived signals on equal terms: a domain whose queue is
    backed up AND whose cluster is red reports the worse of the two, and the reason
    list names both. A `healthy` gauge contributes nothing, which is correct — it is
    not evidence against another signal's finding.
    """
    rank = series.health_rank.get(bucket)
    if rank is None:
        return ()
    band = band_from_rank(rank)
    if band is HealthBand.HEALTHY:
        return ()
    return (
        HealthIssue(
            type="reported_dependency",
            message=f"A reported dependency check is {band.value}",
            band=band,
        ),
    )


@dataclass(frozen=True, slots=True)
class BandSegment:
    """A contiguous run of buckets sharing one band.

    Runs rather than per-bucket cells because the timeline draws one rect per
    segment: a 30-day window at hour buckets is 720 cells per domain and ~16,000
    across the platform, which is a payload and a DOM the browser does not need.
    ``buckets`` is retained so a hover can still say how long the run was without
    the client re-deriving it from timestamps.
    """

    band: HealthBand
    start: str
    end: str
    buckets: int

    def to_dict(self) -> dict[str, object]:
        return {
            "band": self.band.value,
            "start": self.start,
            "end": self.end,
            "buckets": self.buckets,
        }


def collapse_segments(bands: list[tuple[str, HealthBand]]) -> tuple[BandSegment, ...]:
    """Collapse ``(timestamp, band)`` pairs into contiguous same-band runs.

    ``end`` is the timestamp of the run's last bucket, not the start of the next
    one. The client knows the period and can render the trailing width from it;
    inventing an exclusive end here would require this function to know the period
    too, and would be wrong for the final bucket of a window.
    """
    segments: list[BandSegment] = []
    for timestamp, band in bands:
        if segments and segments[-1].band is band:
            previous = segments[-1]
            segments[-1] = BandSegment(
                band=band,
                start=previous.start,
                end=timestamp,
                buckets=previous.buckets + 1,
            )
            continue
        segments.append(BandSegment(band=band, start=timestamp, end=timestamp, buckets=1))
    return tuple(segments)


@dataclass(frozen=True, slots=True)
class TimelineRow:
    """One row of the timeline: a subject's band per bucket, plus its current state.

    ``current`` is derived from the same series as the segments rather than
    measured separately, which is what guarantees the colour at the right edge of
    the timeline matches the colour on the summary card. Computing it from a second
    source is how those two disagree during an incident — the only time anyone is
    looking at both.

    It is the last **reported** bucket, not the last bucket. CloudWatch publishes on
    a delay of one to three minutes, so the trailing bucket of any window is
    routinely empty; taking it literally would report almost every domain as
    ``unknown`` almost all of the time, and the timeline would be a grey wall with a
    correct-but-useless summary above it.
    """

    id: str
    segments: tuple[BandSegment, ...]
    current: HealthBand
    issues: tuple[dict[str, object], ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "current": self.current.value,
            "segments": [segment.to_dict() for segment in self.segments],
            "issues": list(self.issues),
        }


def timeline_row(
    subject_id: str,
    series: DomainSeries,
    axis: list[str],
    thresholds: HealthThresholds = DEFAULT_THRESHOLDS,
) -> tuple[TimelineRow, list[HealthBand]]:
    """Score one subject across the whole axis.

    Returns the row and its per-bucket bands. The caller needs the unsegmented
    bands to build the platform rollup, and recomputing them from the segments
    would mean expanding runs back out — cheaper and less error-prone to hand them
    over once.

    The issues attached to the row are the *last reported* bucket's, not the
    union across the window. A day of accumulated issues is a changelog, not a
    diagnosis; an operator asking "what is wrong with assets" wants the current
    reasons, and the historical ones are recoverable by narrowing the window.
    """
    bands: list[HealthBand] = []
    pairs: list[tuple[str, HealthBand]] = []
    latest: HealthResult | None = None

    for bucket in axis:
        result = compute_health(signals_at(series, bucket), thresholds)
        bands.append(result.band)
        pairs.append((bucket, result.band))
        if series.reported_at(bucket):
            latest = result

    current = latest.band if latest is not None else HealthBand.UNKNOWN
    issues = tuple(issue.to_dict() for issue in latest.issues) if latest is not None else ()

    return (
        TimelineRow(
            id=subject_id,
            segments=collapse_segments(pairs),
            current=current,
            issues=issues,
        ),
        bands,
    )


def platform_row(
    bands_by_subject: dict[str, list[HealthBand]],
    axis: list[str],
    *,
    reported_by_subject: dict[str, list[bool]] | None = None,
    subject_id: str = "platform",
) -> TimelineRow:
    """Roll subject rows up into the platform row, worst-rank-wins per bucket.

    Only subjects that reported in a given bucket contribute to that bucket. See
    the module docstring: including idle domains would hold the platform row at
    ``unknown`` indefinitely, since on a 22-domain platform something is always
    quiet. A bucket with no reporting subject stays ``unknown``, which is the same
    contract :func:`shared_utilities.health.rollup_subjects` uses for an empty
    contributing set.
    """
    pairs: list[tuple[str, HealthBand]] = []
    current = HealthBand.UNKNOWN

    for index, bucket in enumerate(axis):
        contributing: list[HealthBand] = []
        for subject_id_key, bands in bands_by_subject.items():
            if index >= len(bands):
                continue
            reported = reported_by_subject.get(subject_id_key) if reported_by_subject else None
            if reported is not None and (index >= len(reported) or not reported[index]):
                continue
            contributing.append(bands[index])

        if contributing:
            band = worst_band(contributing)
            # Same trailing-lag reasoning as timeline_row: the last bucket with any
            # reporting subject is "now", not the last bucket on the axis.
            current = band
        else:
            band = HealthBand.UNKNOWN
        pairs.append((bucket, band))

    return TimelineRow(
        id=subject_id,
        segments=collapse_segments(pairs),
        current=current,
    )
