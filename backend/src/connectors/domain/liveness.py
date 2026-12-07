"""Scheduled connector-liveness signals — pure, no I/O.

A scheduled probe re-verifies each connector's delivery *configuration* and derives the
liveness signals the health engine consumes. The design guard is deliberate:

- **Config-verification failure** (the EventBridge rule got disabled, the S3 notification was
  removed, cross-account read access was revoked) flags the connector degraded — this is a real,
  actionable misconfiguration.
- **Mere event silence** does NOT flag degraded. A quiet bucket is healthy, not broken; the
  "no successful ingest > 30 min *while the queue is non-empty*" band already covers a genuine
  stall, and it is computed elsewhere from queue depth + last-ingest.

This module owns the pure decisions; the probe handler gathers the raw AWS facts and persists
the results.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class ConfigVerification:
    """Outcome of re-verifying a connector's delivery configuration."""

    failed: bool = False
    reasons: list[str] = field(default_factory=list)


def evaluate_config_verification(
    *,
    rule_enabled: bool,
    notification_configured: bool,
    access_ok: bool,
) -> ConfigVerification:
    """Decide whether a connector's delivery config is broken.

    Any of: the EventBridge rule disabled/missing, the S3 notification not configured, or
    cross-account read access lost → ``failed`` with human-readable reasons. All present → OK.
    """
    reasons: list[str] = []
    if not rule_enabled:
        reasons.append("EventBridge rule is disabled or missing")
    if not notification_configured:
        reasons.append("S3 bucket notification is not configured for this connector")
    if not access_ok:
        reasons.append("Cross-account read access to the source bucket failed")
    return ConfigVerification(failed=bool(reasons), reasons=reasons)


#: Namespace the connector Worker publishes its per-object metrics to.
CONNECTOR_METRICS_NAMESPACE = "MediaLake/Connectors"


def realtime_metric_expression(
    metric_name: str, connector_id: str, period: int, *, origin: str | None = "realtime"
) -> str:
    """A metric-math expression summing one connector's realtime ``metric_name``.

    The Worker publishes with more dimensions than ConnectorId + Origin (its default
    ``TenantId``, and Powertools' ``service``), and CloudWatch matches a metric only on
    its EXACT dimension set, so a ``{ConnectorId, Origin}`` query returned nothing:
    ``lastSuccessfulIngest`` was never stamped and the health error rate always read
    0. SEARCH matches on the dimensions named, whatever else is
    present; SUM folds the matching series into one.
    """
    for value in (metric_name, connector_id):
        if '"' in value or "'" in value:
            raise ValueError("metric name and connector id must not contain quotes")
    query = (
        f'Namespace="{CONNECTOR_METRICS_NAMESPACE}" MetricName="{metric_name}" '
        f'ConnectorId="{connector_id}"'
    )
    if origin:
        query += f' Origin="{origin}"'
    return f"SUM(SEARCH('{query}', 'Sum', {int(period)}))"


#: How far behind "now" an ingest-count window ends. EMF metrics arrive late; a window
#: closed too early would miss its last objects for good (the watermark has moved on).
INGEST_COUNT_LAG_SECONDS = 600
#: CloudWatch keeps 5-minute datapoints for 63 days; older windows read as zero.
INGEST_COUNT_MAX_LOOKBACK_SECONDS = 63 * 24 * 3600


def ingest_count_window(
    *, counted_until: str | None, created_at: str | None, now: datetime, period: int = 300
) -> tuple[datetime, datetime] | None:
    """The next ``[start, end)`` window of ingests to add to ``object_count``, or ``None``.

    The count is advanced in closed windows behind a watermark (``counted_until``), so
    each ingest is added once however often or concurrently the probe runs: the write
    is conditional on the watermark it read. A connector with no watermark yet starts
    at its creation time (bounded by metric retention), which backfills what it
    ingested before this existed.
    """
    end_epoch = int(now.timestamp()) - INGEST_COUNT_LAG_SECONDS
    end_epoch -= end_epoch % period
    end = datetime.fromtimestamp(end_epoch, tz=UTC)
    start = _as_datetime(counted_until) or _as_datetime(created_at)
    floor = datetime.fromtimestamp(int(now.timestamp()) - INGEST_COUNT_MAX_LOOKBACK_SECONDS, tz=UTC)
    if start is None or start < floor:
        start = floor
    start_epoch = int(start.timestamp())
    start = datetime.fromtimestamp(start_epoch - start_epoch % period, tz=UTC)
    return (start, end) if start < end else None


def latest_ingest_series(timestamps: list[Any], values: list[Any]) -> str | None:
    """``latest_ingest_iso`` over a GetMetricData series (parallel timestamp/value lists)."""
    return latest_ingest_iso(
        [{"Timestamp": t, "Sum": v} for t, v in zip(timestamps, values, strict=False)]
    )


def latest_ingest_iso(datapoints: list[dict[str, Any]], *, min_count: float = 1.0) -> str | None:
    """Most recent timestamp with a positive ``ObjectsIngested`` sum, as an ISO string.

    Reads the connector's existing ``ObjectsIngested`` metric datapoints so the probe can stamp
    ``last_successful_ingest`` without a per-object write path. ``None`` when nothing was ingested
    in the queried window (the caller leaves any prior value untouched).
    """
    best: datetime | None = None
    for point in datapoints or []:
        total = point.get("Sum")
        ts = point.get("Timestamp")
        if total is None or ts is None:
            continue
        try:
            if float(total) < min_count:
                continue
        except (TypeError, ValueError):
            continue
        moment = _as_datetime(ts)
        if moment is not None and (best is None or moment > best):
            best = moment
    return best.astimezone(UTC).isoformat() if best is not None else None


def build_backlog_metric_datum(
    connector_id: str, count: int, *, now: datetime | None = None
) -> dict[str, Any]:
    """Build a CloudWatch ``HumanReviewBacklog`` gauge datum for one connector.

    The backlog is a DynamoDB count with no native CloudWatch history; emitting this gauge on the
    probe's cadence gives the windowed backlog chart a real time-series.
    """
    return {
        "MetricName": "HumanReviewBacklog",
        "Dimensions": [{"Name": "ConnectorId", "Value": connector_id}],
        "Timestamp": (now or datetime.now(UTC)),
        "Value": max(int(count), 0),
        "Unit": "Count",
    }


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None
