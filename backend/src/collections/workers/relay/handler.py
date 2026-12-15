"""Event relay — the collections table stream to the event bus.

Triggered by the table stream (core, item and rule rows, both images). It turns the change
between the old and the new image of each row into the Collections events of
``contracts/events/collection-*.schema.json`` and publishes them with the row's version. A
service write never publishes directly, so a bus failure cannot drop an event: an event that is
not accepted fails its stream record, which retries and then reaches the dead-letter queue.

Event ids are hashes of the row key, the row's version and the event type, so a redelivered
record republishes the same ids and consumers deduplicate. Records of one collection stay in
order within a batch (see ``infra/stream_relay.py``). The classification is
``domain/stream_events.py`` and the builders are ``domain/events.py``.

Metrics: ``EventsPublished``, ``PublishFailures`` (records reported failed),
``RealtimePublished`` and ``RealtimeRejected`` (best-effort live messages, see
``domain/realtime.py``) and ``RelayLagSeconds`` (the oldest record's age in the batch).
"""

from __future__ import annotations

import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import DomainEvent
from infra.stream_relay import process_batch

logger = Logger()
tracer = Tracer()
metrics = Metrics()


def publish_events_to_bus(events: list[DomainEvent]) -> list[bool]:
    """Publish ``events`` with their stable ids; one acceptance verdict per event.

    Goes through the shared transport (``publish_prepared``), which batches within the
    ``PutEvents`` limits and judges each entry on its own. The helper keeps the ``event_id``
    and ``timestamp`` set in the detail, so a redelivered event is the same event.
    """
    from shared_utilities.events import prepare_detail, publish_prepared

    prepared = [prepare_detail(event.source, event.detail_type, event.detail) for event in events]
    return publish_prepared(prepared)


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Relay a batch of table-stream records. Returns ``batchItemFailures``."""
    outcome = process_batch(event.get("Records", []), publish_events_to_bus, now=time.time())

    metrics.add_metric(name="EventsPublished", unit=MetricUnit.Count, value=outcome.published)
    metrics.add_metric(
        name="RealtimePublished", unit=MetricUnit.Count, value=outcome.realtime_published
    )
    metrics.add_metric(
        name="RealtimeRejected", unit=MetricUnit.Count, value=outcome.realtime_rejected
    )
    metrics.add_metric(name="PublishFailures", unit=MetricUnit.Count, value=len(outcome.failed))
    metrics.add_metric(
        name="RelayLagSeconds", unit=MetricUnit.Seconds, value=outcome.max_lag_seconds
    )
    logger.info(
        "Relay batch complete",
        extra={
            "published": outcome.published,
            "rejected": outcome.rejected,
            "realtime_published": outcome.realtime_published,
            "realtime_rejected": outcome.realtime_rejected,
            "unprocessable": outcome.unprocessable,
            "skipped": outcome.skipped,
            "failed": len(outcome.failed),
        },
    )
    return {"batchItemFailures": [{"itemIdentifier": s} for s in outcome.failed]}
