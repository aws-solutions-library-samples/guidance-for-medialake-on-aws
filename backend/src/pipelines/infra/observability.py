"""Self-observability metrics for the ingestion/tiering pipeline.

The capability observes its own health so silent divergence or backlog is caught
and alerted. This module centralizes the metric names + emit helpers used by the
indexer (DDB→OpenSearch lag), the archiver (archival success/failure, DLQ), and
the ingest processors (failures). Metric emission goes through Powertools EMF;
the computation helpers are pure so they are unit-testable without CloudWatch.

Alarms on these metrics (lag/DLQ-depth/failure-rate breaching thresholds) are
provisioned in infra/ (CDK) — not here.
"""

from __future__ import annotations

from typing import Any

# Metric names (single source of truth so alarms + emitters agree).
METRIC_INDEXER_LAG_SECONDS = "IndexerLagSeconds"
METRIC_INDEX_SUCCESS = "IndexSuccess"
METRIC_INDEX_FAILURE = "IndexFailure"
METRIC_ARCHIVE_SUCCESS = "ArchiveSuccess"
METRIC_ARCHIVE_FAILURE = "ArchiveFailure"
METRIC_INGEST_FAILURE = "IngestFailure"
METRIC_REALTIME_DELIVERY_FAILURE = "RealtimeDeliveryFailure"

METRICS_NAMESPACE = "MediaLake/PipelineObservability"


def compute_indexer_lag_seconds(
    approximate_creation_millis: float | None,
    now_millis: float,
) -> float | None:
    """DDB→OpenSearch indexer lag = now − stream record creation time.

    ``approximate_creation_millis`` is DynamoDB Streams'
    ``ApproximateCreationDateTime`` (epoch millis). Returns None when unavailable
    (can't compute lag), else a non-negative lag in seconds (clamped at 0 to
    tolerate minor clock skew).
    """
    if not approximate_creation_millis:
        return None
    return max(0.0, (now_millis - approximate_creation_millis) / 1000.0)


def stream_record_creation_millis(record: dict[str, Any]) -> float | None:
    """Extract ApproximateCreationDateTime (epoch millis) from a Streams record."""
    ts = record.get("dynamodb", {}).get("ApproximateCreationDateTime")
    if ts is None:
        return None
    # boto3 delivers this as epoch SECONDS (float); normalize to millis.
    return float(ts) * 1000.0


def emit_metric(metrics: Any, name: str, value: float = 1.0, unit: str = "Count") -> None:
    """Emit a single metric via a Powertools Metrics instance (best-effort).

    Isolated + defensive so a metrics backend hiccup never fails ingest.
    """
    try:
        from aws_lambda_powertools.metrics import MetricUnit

        unit_enum = getattr(MetricUnit, unit, MetricUnit.Count)
        metrics.add_metric(name=name, unit=unit_enum, value=value)
    except Exception:  # noqa: BLE001 — never let metrics break the data path
        pass
