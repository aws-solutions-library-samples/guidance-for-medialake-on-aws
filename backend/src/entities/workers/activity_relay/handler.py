"""Activity relay — DynamoDB stream handler (the fast path).

The entities-data stream is filtered (in the event source mapping) to inserts of
``ACT#`` rows, so every record here is a newly committed Activity row. Each is
delivered to its pending sinks; rows that fail are reported as batch item
failures and retried on their shard, and the sweeper picks up anything the
stream gives up on. ``NEW_IMAGE`` already carries the row, so no read is needed.
"""

from __future__ import annotations

from typing import Any

try:
    import logic  # Lambda runtime: the handler's directory is the import root
    import sinks as sinks_module
except ModuleNotFoundError:  # tests import as a package
    from workers.activity_relay import logic
    from workers.activity_relay import sinks as sinks_module

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()
_deserialize = TypeDeserializer().deserialize


def _row(record: dict[str, Any]) -> dict[str, Any] | None:
    image = (record.get("dynamodb") or {}).get("NewImage")
    if not image:
        return None
    return {k: _deserialize(v) for k, v in image.items()}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    records = event.get("Records") or []
    by_coords: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    for record in records:
        if record.get("eventName") != "INSERT":
            continue
        row = _row(record)
        if not row or not str(row.get("SK", "")).startswith("ACT#"):
            continue
        rows.append(row)
        by_coords[str(logic.Coordinates(str(row["PK"]), str(row["SK"])))] = str(
            (record.get("dynamodb") or {}).get("SequenceNumber") or ""
        )
    delivery = logic.deliver_detailed(rows, sinks_module.default_sinks())
    failed = delivery.failed
    metrics.add_metric(name="ActivityRelayed", unit=MetricUnit.Count, value=len(rows) - len(failed))
    if failed:
        # ActivityRelayFailed stays the total (an alarm uses it); the split says which sink.
        metrics.add_metric(name="ActivityRelayFailed", unit=MetricUnit.Count, value=len(failed))
        metrics.add_metric(
            name="ActivityRelayPublishFailed",
            unit=MetricUnit.Count,
            value=len(delivery.publish_failed),
        )
        metrics.add_metric(
            name="ActivityRelayIndexFailed", unit=MetricUnit.Count, value=len(delivery.index_failed)
        )
    return {
        "batchItemFailures": [
            {"itemIdentifier": by_coords[str(c)]} for c in failed if by_coords.get(str(c))
        ]
    }
