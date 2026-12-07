"""Canonical health vocabulary and scoring — pure, no I/O, no AWS imports.

This module is the Python binding of ``contracts/health/health-bands.json``, the
single cross-language definition of how Media Lake talks about health. Every
surface that reports health uses these bands: platform services, connectors,
pipelines, model providers, satellite regions. A conformance test asserts the
enums here match the contract exactly — that test is what prevents a fifth
vocabulary appearing (there were four before the contract existed).

Two separations are load-bearing:

**Bands vs lifecycle.** A band answers "is the work getting done"; a lifecycle
answers "is this thing supposed to be working at all". A paused connector is
idle by choice, not degraded, so lifecycle is a *separate field* and the
deliberate states are excluded from rollups entirely. Conflating them is how a
"what's wrong" view fills up with things that are deliberately switched off.

**Rank vs severity.** Rollup uses ``BAND_RANK``, a unique total order
(``healthy 0 < unknown 1 < degraded 2 < error 3``), so worst-rank-wins never
needs a tie-break. ``unknown`` sits above ``healthy`` because silence is not
health, and below ``degraded`` because "we don't know" is weaker evidence than
"we know something is wrong" — so a known warning always dominates a silence.
``BAND_SEVERITY`` is the coarser operator-facing axis for alarm routing, where
``unknown`` and ``degraded`` deliberately collapse together.

Scoring is deliberately dumb and cheap: ``compute_health`` is called once per
time bucket per domain when the timeline is reconstructed from CloudWatch
history, so it must stay allocation-light and free of I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

__all__ = [
    "BAND_ALIASES",
    "BAND_RANK",
    "BAND_SEVERITY",
    "DEFAULT_THRESHOLDS",
    "LIFECYCLE_ALIASES",
    "LIFECYCLE_HEALTH_APPLIES",
    "LIFECYCLE_INCLUDE_IN_ROLLUP",
    "HealthBand",
    "HealthCheck",
    "HealthIssue",
    "HealthResult",
    "HealthSignals",
    "HealthSubject",
    "HealthThresholds",
    "Lifecycle",
    "compute_health",
    "resolve_band",
    "resolve_lifecycle",
    "rollup",
    "rollup_subjects",
    "worst_band",
]


# ---------------------------------------------------------------------------
# Vocabulary — mirrors contracts/health/health-bands.json
# ---------------------------------------------------------------------------


class HealthBand(StrEnum):
    """The four canonical health bands. Nothing may emit any other string."""

    HEALTHY = "healthy"
    UNKNOWN = "unknown"
    DEGRADED = "degraded"
    ERROR = "error"


class Lifecycle(StrEnum):
    """The five canonical lifecycle states. Orthogonal to :class:`HealthBand`."""

    ACTIVE = "active"
    SYNCING = "syncing"
    PAUSED = "paused"
    PROVISIONING = "provisioning"
    NOT_CONFIGURED = "not_configured"


#: Unique total order for worst-rank-wins rollup. Uniqueness is what lets
#: :func:`rollup` avoid a tie-break rule; the conformance test pins it.
BAND_RANK: dict[HealthBand, int] = {
    HealthBand.HEALTHY: 0,
    HealthBand.UNKNOWN: 1,
    HealthBand.DEGRADED: 2,
    HealthBand.ERROR: 3,
}

#: Coarse operator-facing severity, for alarm routing and sort order.
#: ``unknown`` and ``degraded`` share a severity but not a rank.
BAND_SEVERITY: dict[HealthBand, str] = {
    HealthBand.HEALTHY: "none",
    HealthBand.UNKNOWN: "warning",
    HealthBand.DEGRADED: "warning",
    HealthBand.ERROR: "critical",
}

#: Legacy/upstream strings accepted on *input* only. Nothing may emit these.
#: Covers the four pre-contract vocabularies and OpenSearch cluster colours.
BAND_ALIASES: dict[str, HealthBand] = {
    "green": HealthBand.HEALTHY,
    "ok": HealthBand.HEALTHY,
    "up": HealthBand.HEALTHY,
    "unreported": HealthBand.UNKNOWN,
    "stale": HealthBand.UNKNOWN,
    "no_data": HealthBand.UNKNOWN,
    "yellow": HealthBand.DEGRADED,
    "warning": HealthBand.DEGRADED,
    "warn": HealthBand.DEGRADED,
    "unhealthy": HealthBand.ERROR,
    "red": HealthBand.ERROR,
    "unavailable": HealthBand.ERROR,
    "failed": HealthBand.ERROR,
    "down": HealthBand.ERROR,
}

LIFECYCLE_ALIASES: dict[str, Lifecycle] = {
    "enabled": Lifecycle.ACTIVE,
    "running": Lifecycle.ACTIVE,
    "backfilling": Lifecycle.SYNCING,
    "inactive": Lifecycle.PAUSED,
    "disabled": Lifecycle.PAUSED,
    "suspended": Lifecycle.PAUSED,
    "creating": Lifecycle.PROVISIONING,
    "pending": Lifecycle.PROVISIONING,
    "not_deployed": Lifecycle.NOT_CONFIGURED,
    "absent": Lifecycle.NOT_CONFIGURED,
}

#: Whether health signals are meaningful in a lifecycle state. When ``False`` a
#: computed band should be suppressed rather than displayed.
LIFECYCLE_HEALTH_APPLIES: dict[Lifecycle, bool] = {
    Lifecycle.ACTIVE: True,
    Lifecycle.SYNCING: True,
    Lifecycle.PAUSED: False,
    Lifecycle.PROVISIONING: False,
    Lifecycle.NOT_CONFIGURED: False,
}

#: Whether a subject in a lifecycle state contributes to a parent rollup.
#: ``False`` for the deliberate and transitional states, so an intentionally
#: paused or undeployed subject can never colour the platform band.
LIFECYCLE_INCLUDE_IN_ROLLUP: dict[Lifecycle, bool] = {
    Lifecycle.ACTIVE: True,
    Lifecycle.SYNCING: True,
    Lifecycle.PAUSED: False,
    Lifecycle.PROVISIONING: False,
    Lifecycle.NOT_CONFIGURED: False,
}


def resolve_band(value: Any, *, default: HealthBand = HealthBand.UNKNOWN) -> HealthBand:
    """Coerce an arbitrary value to a canonical band.

    Accepts a canonical name, a registered alias, or a :class:`HealthBand`.
    Anything unrecognised — including ``None`` and the empty string — resolves to
    ``default`` (``unknown``), never to ``healthy``: an unparseable status is an
    absence of evidence, and defaulting it green is how a broken reporter starts
    looking fine.
    """
    if isinstance(value, HealthBand):
        return value
    if not isinstance(value, str):
        return default
    key = value.strip().lower()
    if not key:
        return default
    try:
        return HealthBand(key)
    except ValueError:
        return BAND_ALIASES.get(key, default)


def resolve_lifecycle(value: Any, *, default: Lifecycle = Lifecycle.ACTIVE) -> Lifecycle:
    """Coerce an arbitrary value to a canonical lifecycle state.

    Unlike :func:`resolve_band` the safe default is ``active``: assuming a
    subject is serving means its health still counts toward the rollup, which
    fails loud rather than silently dropping a subject from the platform view.
    """
    if isinstance(value, Lifecycle):
        return value
    if not isinstance(value, str):
        return default
    key = value.strip().lower()
    if not key:
        return default
    try:
        return Lifecycle(key)
    except ValueError:
        return LIFECYCLE_ALIASES.get(key, default)


# ---------------------------------------------------------------------------
# Result shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HealthIssue:
    """One reason a subject is not healthy.

    ``type`` is a stable machine key (safe to branch on or aggregate by);
    ``message`` is operator-facing prose that names the measured value and the
    threshold it crossed, because "degraded" without a number is not actionable.
    """

    type: str
    message: str
    band: HealthBand
    since: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": self.type,
            "message": self.message,
            "band": self.band.value,
        }
        if self.since is not None:
            payload["since"] = self.since
        return payload


@dataclass(frozen=True, slots=True)
class HealthCheck:
    """The outcome of one dependency probe in a domain self-test.

    A check that could not complete reports ``unknown`` — never ``healthy``.
    ``latency_ms`` is retained even for failures because a 3-second timeout and
    an 8-millisecond refusal are different problems.
    """

    id: str
    band: HealthBand
    latency_ms: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": self.id, "band": self.band.value}
        if self.latency_ms is not None:
            payload["latencyMs"] = self.latency_ms
        if self.error is not None:
            payload["error"] = self.error
        return payload


@dataclass(frozen=True, slots=True)
class HealthResult:
    """A computed band plus the issues that produced it."""

    band: HealthBand
    issues: tuple[HealthIssue, ...] = ()
    lifecycle: Lifecycle = Lifecycle.ACTIVE

    @property
    def severity(self) -> str:
        return BAND_SEVERITY[self.band]

    @property
    def counts_toward_rollup(self) -> bool:
        return LIFECYCLE_INCLUDE_IN_ROLLUP[self.lifecycle]

    def to_dict(self) -> dict[str, Any]:
        return {
            "band": self.band.value,
            "lifecycle": self.lifecycle.value,
            "severity": self.severity,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True, slots=True)
class HealthSubject:
    """A named thing with a band and a lifecycle, for rollup purposes."""

    id: str
    band: HealthBand
    lifecycle: Lifecycle = Lifecycle.ACTIVE


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HealthThresholds:
    """Tunable thresholds, injected so a domain can tighten one without forking.

    Defaults carry over the values the connectors domain already ran in
    production. A threshold of ``None`` disables that signal entirely, which is
    how a domain opts out of a dimension it has no meaningful data for — rather
    than passing a sentinel that scores as healthy.
    """

    oldest_message_degraded_seconds: float | None = 5 * 60
    oldest_message_error_seconds: float | None = 30 * 60
    error_rate_degraded: float | None = 0.02
    error_rate_error: float | None = 0.10
    # Absolute error count per bucket, alongside the rate. Rate alone hides real
    # failures in a busy domain: six errors against a thousand invocations is 0.6%,
    # never crosses either rate threshold, and yet trips the per-function Lambda
    # alarm — so the timeline drew an alarm marker over a row that stayed green.
    # Any error is a warning; more than 5 is an error, the same count and
    # comparison as the per-function alarm. It is deliberately looser in scope than
    # the alarm — counted across the whole domain and over a single bucket rather
    # than per function over two periods — so a row can go red without a page, but
    # an attributed function can no longer page over a green row. Callers whose
    # bucket is wider than the alarm period scale ``error_count_error`` (see
    # ``thresholds_for_period``).
    error_count_degraded: int | None = 1
    error_count_error: int | None = 5
    no_success_error_seconds: float | None = 30 * 60
    # Any throttling at all is a warning: it means work was refused, not slow.
    throttle_degraded_count: int | None = 1
    # Optional latency dimension — off by default because a sensible p95 budget
    # is per-domain and a wrong global default would flap every timeline.
    p95_duration_degraded_seconds: float | None = None
    p95_duration_error_seconds: float | None = None

    def with_overrides(self, **overrides: Any) -> HealthThresholds:
        """Return a copy with specific thresholds replaced."""
        return replace(self, **overrides)


DEFAULT_THRESHOLDS = HealthThresholds()


# ---------------------------------------------------------------------------
# Signals
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class HealthSignals:
    """The measured inputs to :func:`compute_health`.

    Every field must be derivable from a published CloudWatch metric:
    the band timeline is reconstructed by replaying these over historical metric
    buckets, so a signal that only exists in memory at request time would make
    "now" and "then" disagree. If a new signal is not a published metric, publish
    it as an EMF gauge first.

    ``reported=False`` is how a caller says "there was no data in this bucket",
    which scores ``unknown`` rather than defaulting every zero to healthy.
    """

    reported: bool = True
    queue_depth: int = 0
    oldest_message_age_seconds: float = 0.0
    dlq_depth: int = 0
    backlog: int = 0
    error_rate: float = 0.0
    error_count: int = 0
    throttle_count: int = 0
    p95_duration_seconds: float | None = None
    seconds_since_last_success: float | None = None
    config_verification_failed: bool = False
    lifecycle: Lifecycle = Lifecycle.ACTIVE
    extra_issues: tuple[HealthIssue, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def worst_band(bands: object) -> HealthBand:
    """The highest-ranked band in an iterable, or ``healthy`` when empty."""
    ranked = [resolve_band(band) for band in bands]  # type: ignore[union-attr]
    if not ranked:
        return HealthBand.HEALTHY
    return max(ranked, key=lambda band: BAND_RANK[band])


def compute_health(
    signals: HealthSignals,
    thresholds: HealthThresholds = DEFAULT_THRESHOLDS,
) -> HealthResult:
    """Resolve a band from measured signals, worst-band-wins.

    Ordering note: an unreported bucket short-circuits to ``unknown`` and does
    not evaluate the other signals, because their zero-values would otherwise
    read as a healthy measurement rather than an absent one.
    """
    lifecycle = signals.lifecycle

    if not signals.reported:
        return HealthResult(
            band=HealthBand.UNKNOWN,
            issues=(
                HealthIssue(
                    type="not_reporting",
                    message="No signals were reported for this window",
                    band=HealthBand.UNKNOWN,
                ),
            ),
            lifecycle=lifecycle,
        )

    # A subject whose lifecycle says health is meaningless reports its lifecycle,
    # not a fabricated band. A paused connector has an empty queue by design;
    # scoring that as "healthy" would be just as misleading as "degraded".
    if not LIFECYCLE_HEALTH_APPLIES[lifecycle]:
        return HealthResult(band=HealthBand.UNKNOWN, issues=(), lifecycle=lifecycle)

    issues: list[HealthIssue] = []

    def flag(band: HealthBand, issue_type: str, message: str) -> None:
        issues.append(HealthIssue(type=issue_type, message=message, band=band))

    # --- oldest queued message -------------------------------------------
    age = signals.oldest_message_age_seconds
    error_age = thresholds.oldest_message_error_seconds
    degraded_age = thresholds.oldest_message_degraded_seconds
    if error_age is not None and age > error_age:
        flag(
            HealthBand.ERROR,
            "oldest_message",
            f"Oldest message age {int(age)}s exceeds {int(error_age)}s",
        )
    elif degraded_age is not None and age >= degraded_age:
        flag(
            HealthBand.DEGRADED,
            "oldest_message",
            f"Oldest message age {int(age)}s exceeds {int(degraded_age)}s",
        )

    # --- error rate -------------------------------------------------------
    rate = signals.error_rate
    if thresholds.error_rate_error is not None and rate > thresholds.error_rate_error:
        flag(
            HealthBand.ERROR,
            "error_rate",
            f"Error rate {rate:.1%} exceeds {thresholds.error_rate_error:.0%}",
        )
    elif thresholds.error_rate_degraded is not None and rate >= thresholds.error_rate_degraded:
        flag(
            HealthBand.DEGRADED,
            "error_rate",
            f"Error rate {rate:.1%} exceeds {thresholds.error_rate_degraded:.0%}",
        )

    # --- error count ------------------------------------------------------
    # Independent of the rate check above, so a busy domain's real failures are not
    # diluted into green. Both may flag; worst-band-wins picks the band and the
    # issue list names both reasons.
    count = signals.error_count
    if thresholds.error_count_error is not None and count > thresholds.error_count_error:
        flag(
            HealthBand.ERROR,
            "error_count",
            f"{count} error(s) exceeds {thresholds.error_count_error}",
        )
    elif thresholds.error_count_degraded is not None and count >= thresholds.error_count_degraded:
        flag(
            HealthBand.DEGRADED,
            "error_count",
            f"{count} error(s) reported",
        )

    # --- throttling -------------------------------------------------------
    if (
        thresholds.throttle_degraded_count is not None
        and signals.throttle_count >= thresholds.throttle_degraded_count
    ):
        flag(
            HealthBand.DEGRADED,
            "throttled",
            f"{signals.throttle_count} invocation(s) throttled",
        )

    # --- latency ----------------------------------------------------------
    p95 = signals.p95_duration_seconds
    if p95 is not None:
        if (
            thresholds.p95_duration_error_seconds is not None
            and p95 > thresholds.p95_duration_error_seconds
        ):
            flag(
                HealthBand.ERROR,
                "latency",
                f"p95 duration {p95:.2f}s exceeds {thresholds.p95_duration_error_seconds:.2f}s",
            )
        elif (
            thresholds.p95_duration_degraded_seconds is not None
            and p95 >= thresholds.p95_duration_degraded_seconds
        ):
            flag(
                HealthBand.DEGRADED,
                "latency",
                f"p95 duration {p95:.2f}s exceeds {thresholds.p95_duration_degraded_seconds:.2f}s",
            )

    # --- dead-letter backlog ---------------------------------------------
    if signals.dlq_depth > 0:
        flag(
            HealthBand.DEGRADED,
            "dlq_backlog",
            f"{signals.dlq_depth} message(s) in the dead-letter queue",
        )

    # --- operator backlog -------------------------------------------------
    if signals.backlog > 0:
        flag(
            HealthBand.DEGRADED,
            "backlog",
            f"{signals.backlog} item(s) awaiting operator action",
        )

    # --- stalled work -----------------------------------------------------
    # Only meaningful when there is work waiting: a quiet queue with no recent
    # success is an idle system, not a stalled one.
    since_success = signals.seconds_since_last_success
    if (
        since_success is not None
        and thresholds.no_success_error_seconds is not None
        and since_success > thresholds.no_success_error_seconds
        and signals.queue_depth > 0
    ):
        flag(
            HealthBand.ERROR,
            "stalled",
            f"No success for {int(since_success)}s while {signals.queue_depth} "
            "message(s) are queued",
        )

    # --- delivery configuration ------------------------------------------
    if signals.config_verification_failed:
        flag(
            HealthBand.DEGRADED,
            "config_verification",
            "Delivery configuration verification failed",
        )

    issues.extend(signals.extra_issues)

    band = worst_band([issue.band for issue in issues])
    return HealthResult(band=band, issues=tuple(issues), lifecycle=lifecycle)


# ---------------------------------------------------------------------------
# Rollup
# ---------------------------------------------------------------------------


def rollup(bands: object) -> HealthBand:
    """Worst-rank-wins over bands, ignoring lifecycle.

    Use :func:`rollup_subjects` when lifecycle matters — which is nearly always
    at the platform level, where paused and undeployed subjects must not count.
    """
    return worst_band(bands)  # type: ignore[arg-type]


def rollup_subjects(subjects: object) -> HealthBand:
    """Worst-rank-wins over subjects, excluding lifecycles that don't roll up.

    An empty contributing set returns ``unknown``, not ``healthy``: a platform
    where every subject is paused or undeployed has told us nothing about
    whether it works, and reporting that as green is the exact failure this
    vocabulary exists to prevent. A genuinely empty input (no subjects at all)
    also returns ``unknown`` for the same reason.
    """
    contributing = [
        subject.band  # type: ignore[union-attr]
        for subject in subjects  # type: ignore[union-attr]
        if LIFECYCLE_INCLUDE_IN_ROLLUP[resolve_lifecycle(subject.lifecycle)]  # type: ignore[union-attr]
    ]
    if not contributing:
        return HealthBand.UNKNOWN
    return worst_band(contributing)
