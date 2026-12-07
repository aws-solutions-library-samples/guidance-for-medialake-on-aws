"""outbox_relay worker Lambda entry point.

Reads the ``{prefix}-{env}-agents-outbox-relay`` queue (the stream dispatcher
fans every outbox INSERT here), publishes each record to the deployment bus with
``publish_event`` and stamps ``publishedAt`` on the source row. SQS
batch 10, partial batch response: a record that fails to publish is reported so
the queue redelivers it, and a persistently failing one lands in the DLQ.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

# Dual-context import. Lambda loads handler.py as a TOP-LEVEL module
# (handler="handler.handler"), where a relative import raises ImportModuleError;
# the test suite loads this same file by path. Try the flat import first, then
# the package-relative one.
try:  # pragma: no cover - the Lambda flat-module context
    from logic import activity_item, build_event, parse_outbox_body, stamp_published
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import (  # type: ignore[no-redef]
        activity_item,
        build_event,
        parse_outbox_body,
        stamp_published,
    )

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_AGENTS_TABLE_ENV = "AGENTS_TABLE_NAME"
_EVENT_BUS_ENV = "EVENT_BUS_NAME"

_events_client = None
_table = None


def _event_bus() -> str:
    return os.environ.get(_EVENT_BUS_ENV, "")


def _events():
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


def _agents_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ.get(_AGENTS_TABLE_ENV, ""))
    return _table


def _publish(event: dict[str, Any]) -> None:
    """Publish one EventBridge-shaped event to the deployment bus.

    Through the shared ``shared_utilities.events.publish_detail``: the
    outbox detail already carries the full envelope (event_id,
    tenant_id, correlation_id, performed_by, schema_version, occurred_at — built
    by the AuditWriter / emitter), and publish_detail keeps every value the row
    set and stamps the row's own tenant. It checks ``FailedEntryCount``: a
    rejected entry raises here, so the message is redelivered and the row is not
    stamped published.
    """
    from shared_utilities.events import publish_detail, v2_bus_arn

    detail = dict(event["detail"])
    event_id = publish_detail(
        event["source"],
        event["detail-type"],
        detail,
        tenant_id=str(detail.get("tenant_id") or "") or None,
        event_bus_name=_event_bus(),
        # An injected client always means the classic bus. Agents events are
        # V2-produced (their consumers, the task callback among them, are EventsV2
        # subscribers, and the bridge carries only V2 to classic), so with a V2 bus
        # the shared publisher picks the transport.
        client=None if v2_bus_arn() else _events(),
    )
    if event_id is None:
        raise RuntimeError(f"the bus did not accept {event['detail-type']}")


def _project_activity(outbox_row: dict[str, Any]) -> None:
    """Keep a server's activity entry for this audit record.

    The relay is the one reader of every outbox row, so the call path writes
    nothing more. Idempotent: a redelivery rewrites the same key.
    """
    item = activity_item(outbox_row)
    if item is not None:
        _agents_table().put_item(Item=item)


def _stamp(stamp: dict[str, Any]) -> None:
    """Set ``publishedAt`` on the source outbox row."""
    _agents_table().update_item(
        Key={"PK": stamp["PK"], "SK": stamp["SK"]},
        UpdateExpression="SET publishedAt = :p",
        ExpressionAttributeValues={":p": stamp["published_at"]},
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Publish each queued outbox record, returning partial-batch failures."""
    failures: list[dict[str, str]] = []
    published = 0
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            outbox_row = parse_outbox_body(record.get("body", "{}"))
            _publish(build_event(outbox_row))
            _project_activity(outbox_row)
            _stamp(stamp_published(outbox_row, published_at=utc_iso()))
            published += 1
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Outbox relay failed; queue will redeliver",
                extra={"message_id": message_id, "error": str(exc)},
            )
            metrics.add_metric(name="OutboxRelayFailed", unit=MetricUnit.Count, value=1)
            failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="OutboxRelayed", unit=MetricUnit.Count, value=published)
    return {"batchItemFailures": failures}
