"""Health thresholds for deployments and MCP servers.

Pure functions over HealthObservation rows. The 5-minute health
worker feeds them; Router reads the result from the deployment row.
Zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import Health, HealthObservation

#: The last N run starts that, all failed, make a deployment unhealthy.
UNHEALTHY_CONSECUTIVE_STARTS = 5
#: The window and failure share above which a deployment is degraded.
DEGRADED_WINDOW = timedelta(minutes=15)
DEGRADED_FAILURE_SHARE = 0.20
#: Consecutive failed probes that make a server unhealthy.
UNHEALTHY_CONSECUTIVE_PROBES = 3


def _at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _newest_first(rows: list[HealthObservation]) -> list[HealthObservation]:
    return sorted(rows, key=lambda o: _at(o.observed_at), reverse=True)


def deployment_health(
    *, runtime_ready: bool | None, starts: list[HealthObservation], now: str
) -> Health:
    """A deployment's health from runtime readiness and its recent starts.

    ``runtime_ready`` None means the runtime has never been checked.
    """
    if runtime_ready is None:
        return Health.UNKNOWN
    if not runtime_ready:
        return Health.UNHEALTHY
    recent = _newest_first([o for o in starts if o.source == "run-start"])
    last = recent[:UNHEALTHY_CONSECUTIVE_STARTS]
    if len(last) == UNHEALTHY_CONSECUTIVE_STARTS and all(o.outcome == "failure" for o in last):
        return Health.UNHEALTHY
    cutoff = _at(now) - DEGRADED_WINDOW
    window = [o for o in recent if _at(o.observed_at) >= cutoff]
    if window:
        failed = sum(1 for o in window if o.outcome == "failure")
        if failed / len(window) > DEGRADED_FAILURE_SHARE:
            return Health.DEGRADED
    return Health.HEALTHY


def server_health(probes: list[HealthObservation]) -> Health:
    """3 failed probes in a row is unhealthy, a failed last probe is
    degraded, and a successful probe resets the count."""
    ordered = _newest_first(probes)
    if not ordered:
        return Health.UNKNOWN
    streak = 0
    for probe in ordered:
        if probe.outcome != "failure":
            break
        streak += 1
    if streak >= UNHEALTHY_CONSECUTIVE_PROBES:
        return Health.UNHEALTHY
    if streak:
        return Health.DEGRADED
    return Health.HEALTHY
