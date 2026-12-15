"""Auth projection consumer: access-fact events → ``authz-projection`` resource rows.

EventBridge (``CollectionAccessChanged``) → SQS → this worker. Each event is mapped to a
row by the registered mapper (``projection_mapper.MAPPERS``) and written with a
conditional put that keeps only the newest row (``projection_writer``). A replay or an
older event is a no-op and counts as success. An event of a tenant that Auth has erased is
dropped the same way (the writer finds the tenant's erasure marker).

Failure handling, per record (partial batch response):

* a malformed event cannot succeed on retry, but it is not acknowledged either: it is
  reported as failed so it is redelivered and then lands in the dead-letter queue, where
  the alarm and the escalator make it visible and replayable. Silently dropping an access
  fact would leave the projection wrong with no signal.
* a DynamoDB failure is reported as failed and retried the same way.

This role is the only writer of the table.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from projection_mapper import MalformedEvent, map_event
from projection_writer import WriteOutcome, write_row

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"

_table: Any = None


def _get_table() -> Any:
    """The projection table, created on first use so importing has no side effects."""
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ[TABLE_ENV])
    return _table


def _count(name: str) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=1)


def _lag_ms(detail: Any, now: datetime) -> float | None:
    """Milliseconds from the event's own timestamp to now; ``None`` if it has none."""
    raw = detail.get("timestamp") if isinstance(detail, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        emitted = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if emitted.tzinfo is None:
        emitted = emitted.replace(tzinfo=UTC)
    return max(0.0, (now - emitted).total_seconds() * 1000)


def apply_event(envelope: dict[str, Any], *, now: datetime) -> WriteOutcome:
    """Project one event. Raises ``MalformedEvent`` or a DynamoDB ``ClientError``."""
    row = map_event(envelope.get("source"), envelope.get("detail-type"), envelope.get("detail"))
    return write_row(_get_table(), row, now=now.isoformat())


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        now = datetime.now(UTC)
        try:
            envelope = json.loads(record.get("body") or "")
            if not isinstance(envelope, dict):
                raise MalformedEvent("message body must be a JSON object")
            outcome = apply_event(envelope, now=now)
        except ValueError as exc:  # includes MalformedEvent and bad JSON
            logger.error(
                "Malformed access event; leaving it for the dead-letter queue",
                extra={"message_id": message_id, "reason": str(exc)},
            )
            _count("ProjectionMalformed")
            failures.append({"itemIdentifier": message_id})
            continue
        except Exception:
            logger.exception("Projection write failed", extra={"message_id": message_id})
            _count("ProjectionWriteFailed")
            failures.append({"itemIdentifier": message_id})
            continue

        if outcome is WriteOutcome.STALE:
            _count("ProjectionStaleIgnored")
            continue
        if outcome is WriteOutcome.ERASED:
            # The tenant's erasure has run: its rows must stay gone, and a retry cannot change
            # that, so the event is acknowledged.
            _count("ProjectionErasedTenantDropped")
            continue
        _count("ProjectionApplied")
        lag = _lag_ms(envelope.get("detail"), now)
        if lag is not None:
            metrics.add_metric(name="ProjectionLagMs", unit=MetricUnit.Milliseconds, value=lag)
    return {"batchItemFailures": failures}
