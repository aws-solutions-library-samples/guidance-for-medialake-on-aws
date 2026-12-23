"""stream_dispatcher worker Lambda entry point.

The second (new) reader on the agents table stream.
Its event-source filter admits only outbox INSERTs and TTL REMOVEs; this handler
routes each admitted record to its consumer queue(s) and forwards it unchanged.
Batch 100, partial batch response: a record that fails to send is reported by
its stream ``SequenceNumber`` so the batch bisects and retries, then dead-letters.
It reads no table.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import (
        COST_FACT,
        DEPROVISION,
        INVOCATIONS_INDEXER,
        INVOCATIONS_PROJECTOR,
        RELAY,
        RUN_ARCHIVER,
        message_body,
        record_tenant,
        route_record,
    )
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import (  # type: ignore[no-redef]
        COST_FACT,
        DEPROVISION,
        INVOCATIONS_INDEXER,
        INVOCATIONS_PROJECTOR,
        RELAY,
        RUN_ARCHIVER,
        message_body,
        record_tenant,
        route_record,
    )

from shared_utilities import background_middleware
from shared_utilities.sqs_send import send_message

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Each logical queue name maps to the env var holding its URL.
_QUEUE_URL_ENV: dict[str, str] = {
    RELAY: "OUTBOX_RELAY_QUEUE_URL",
    COST_FACT: "COST_FACT_ARCHIVER_QUEUE_URL",
    RUN_ARCHIVER: "RUN_ARCHIVER_QUEUE_URL",
    DEPROVISION: "DEPROVISION_FINAL_PASS_QUEUE_URL",
    INVOCATIONS_PROJECTOR: "INVOCATIONS_PROJECTOR_QUEUE_URL",
    INVOCATIONS_INDEXER: "INVOCATIONS_INDEXER_QUEUE_URL",
}

_sqs = None


def _sqs_client():
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def _send(queue: str, record: dict[str, Any]) -> None:
    """Send one record (unchanged) to the given logical queue."""
    queue_url = os.environ.get(_QUEUE_URL_ENV[queue], "")
    if not queue_url:
        raise RuntimeError(f"no queue URL configured for {queue}")
    send_message(
        queue_url,
        message_body(record),
        tenant_id=record_tenant(record),
        client=_sqs_client(),
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Fan each stream record out to its consumer queues (partial batch)."""
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        sequence = (record.get("dynamodb") or {}).get("SequenceNumber", "")
        try:
            for queue in route_record(record):
                _send(queue, record)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Stream dispatch failed; batch will retry",
                extra={"sequence_number": sequence, "error": str(exc)},
            )
            metrics.add_metric(name="StreamDispatchFailed", unit=MetricUnit.Count, value=1)
            failures.append({"itemIdentifier": sequence})
    return {"batchItemFailures": failures}
