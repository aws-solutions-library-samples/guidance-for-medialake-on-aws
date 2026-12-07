"""Stale provisioning detector.

Runs on a 5-minute EventBridge schedule. Scans the pipelines table for any
record stuck in ``status = PROVISIONING`` (or one of its provisioning
sub-stages) with ``updated_at`` older than ``STALE_THRESHOLD_MINUTES``
(default ``20``) and marks them ``FAILED`` with a structured
``deployment_error`` payload whose ``code`` is ``PIPE_TIMEOUT``.

This guards against Deploy Lambda crashes or hangs that would otherwise
leave a pipeline pinned in a provisioning state forever.

"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")
STALE_THRESHOLD_MINUTES = int(os.environ.get("STALE_THRESHOLD_MINUTES", "20"))


# Status values that count as "in-flight provisioning" — any pipeline that
# has not transitioned out of these within the stale threshold is treated
# as stuck.
_PROVISIONING_STATUSES: tuple[str, ...] = (
    "initializing",
    "provisioning",
    "creating_resources",
    "processing_nodes",
    "building_asl",
    "creating_state_machine",
    "creating_event_rules",
    "finalizing",
)


def _get_table(override: Any = None) -> Any:
    """Return the DynamoDB Table resource for the pipelines table.

    Args:
        override: Optional pre-built resource for tests.
    """
    if override is not None:
        return override
    return boto3.resource("dynamodb").Table(PIPELINES_TABLE)


def _now_epoch() -> int:
    """Return the current time as seconds since the epoch."""
    return int(time.time())


def _extract_updated_at_epoch(item: dict[str, Any]) -> int | None:
    """Parse ``updated_at`` from a DynamoDB item into an epoch integer.

    ``PipelineRepository`` writes an ISO-8601 instant (``utc_iso()``), e.g.
    ``2026-08-18T04:06:26.548753Z``. This function used to parse ONLY
    ``int(raw)`` — on the strength of a docstring claiming the repository stored
    a stringified epoch, which it never did — so every real record raised
    ValueError, was skipped as "no timestamp to prove staleness", and the
    detector reported ``candidates: 0`` on every run since it shipped. It was
    silently a no-op, which was found the only way a silent no-op can be: a
    pipeline stuck in ``provisioning`` was never reaped.

    The numeric form is still accepted so a record written by anything that does
    store an epoch keeps working. Returns ``None`` only when the value is truly
    missing or unparseable, so the caller still skips rather than falsely marking
    a record stale.
    """
    raw = item.get("updated_at")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        # Numeric first: an all-digit string is unambiguous, and `fromisoformat`
        # would reject it anyway.
        return int(text)
    except (TypeError, ValueError):
        pass
    try:
        # `fromisoformat` handles the trailing 'Z' from Python 3.11 on; the
        # replace keeps it working on anything older.
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # A naive timestamp from this codebase is UTC by convention; reading it
        # as local time would shift staleness by the host's offset.
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _build_stale_error(stage: str, threshold_minutes: int) -> dict[str, Any]:
    """Build the structured ``deployment_error`` payload for stale records."""
    return {
        "code": "PIPE_TIMEOUT",
        "stage": stage or "unknown",
        "message": (
            f"Pipeline stuck in provisioning for more than {threshold_minutes} "
            "minutes; marking as FAILED"
        ),
        "timestamp": _now_epoch(),
    }


def _mark_failed(table: Any, item: dict[str, Any]) -> bool:
    """Transition a single stale pipeline to ``FAILED``.

    The write is conditional on the record still being in a provisioning
    status so we never clobber a pipeline that recovered since the scan.
    Returns ``True`` when the update succeeded, ``False`` when the
    conditional check failed.
    """
    import json

    pk = item["PK"]
    sk = item["SK"]
    current_status = item.get("status", "provisioning")
    error_payload = _build_stale_error(current_status, STALE_THRESHOLD_MINUTES)
    # ISO-8601, matching what `PipelineRepository` writes. Stamping an epoch here
    # left a reaped pipeline with an `updated_at` in a different format from every
    # other row — which the search index maps as a `date` and the API returns
    # verbatim.
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    try:
        table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression=(
                "SET #status = :failed, #deployment_error = :err, #updated_at = :now"
            ),
            ConditionExpression=Attr("status").is_in(list(_PROVISIONING_STATUSES)),
            ExpressionAttributeNames={
                "#status": "status",
                "#deployment_error": "deployment_error",
                "#updated_at": "updated_at",
            },
            ExpressionAttributeValues={
                ":failed": "failed",
                ":err": json.dumps(error_payload, default=str),
                ":now": now,
            },
        )
        return True
    except Exception as exc:  # noqa: BLE001 — best-effort cleanup
        # ConditionalCheckFailedException is expected when the pipeline
        # transitioned before we could update it; any other error is
        # logged and swallowed so one bad record doesn't stall the scan.
        err_name = type(exc).__name__
        if err_name == "ConditionalCheckFailedException":
            logger.info(
                "Pipeline left provisioning before stale-detector could update it",
                extra={"pk": pk, "sk": sk},
            )
            return False
        logger.exception(
            "Failed to mark pipeline as FAILED",
            extra={"pk": pk, "sk": sk},
        )
        return False


def _scan_stale(table: Any, threshold_minutes: int) -> list[dict[str, Any]]:
    """Scan the pipelines table for stale provisioning records.

    Uses a DynamoDB ``FilterExpression`` rather than a full table read on
    the Lambda side. The scan is pre-filtered on ``status`` so DynamoDB
    only returns in-flight records; we then filter in Python on
    ``updated_at`` to apply the time threshold because ``updated_at`` is
    stored as a string and mixing numeric comparisons with string
    attributes is fragile across legacy writes.
    """
    cutoff = _now_epoch() - threshold_minutes * 60
    scanned: list[dict[str, Any]] = []

    scan_kwargs: dict[str, Any] = {
        "FilterExpression": Attr("status").is_in(list(_PROVISIONING_STATUSES)),
    }

    while True:
        response = table.scan(**scan_kwargs)
        for item in response.get("Items", []):
            updated_at = _extract_updated_at_epoch(item)
            if updated_at is None:
                # Without a timestamp we cannot prove the record is stale.
                continue
            if updated_at < cutoff:
                scanned.append(item)

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key

    return scanned


@background_middleware(logger, tracer, metrics)
def handler(
    event: dict[str, Any],  # noqa: ARG001 — scheduled event, no payload needed
    context: LambdaContext,  # noqa: ARG001
) -> dict[str, Any]:
    """Lambda entry point for the stale provisioning detector."""
    table = _get_table()
    threshold = STALE_THRESHOLD_MINUTES

    stale_records = _scan_stale(table, threshold)
    logger.info(
        "Stale provisioning scan complete",
        extra={
            "candidates": len(stale_records),
            "threshold_minutes": threshold,
        },
    )

    marked = 0
    for item in stale_records:
        if _mark_failed(table, item):
            marked += 1

    metrics.add_metric(
        name="StalePipelinesDetected", unit=MetricUnit.Count, value=len(stale_records)
    )
    metrics.add_metric(name="StalePipelinesMarkedFailed", unit=MetricUnit.Count, value=marked)

    return {
        "scanned": len(stale_records),
        "marked_failed": marked,
        "threshold_minutes": threshold,
    }
