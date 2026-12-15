"""Event-driven, debounced connector queue-stats sampler.

Pushes live queue/DLQ depth gauges to the generalized realtime WebSocket
transport so the Storage Connectors UI updates in near-real-time (~1s) without
polling. Triggered by connector activity events routed through an SQS buffer
(EventBridge rule → SQS → this Lambda): ``ObjectIngested`` (per-object, the
high-frequency drain signal), sync lifecycle events, and dead-letter mutations.

Those dead-letter events come from the *platform* failed-message inbox —
``DlqEventEscalated`` / ``DlqEventReplayed`` / ``DlqEventDiscarded`` on
``media-lake.platform`` — not from a connector-scoped ``DLQEvent*`` set. The
per-connector dead-letter API those older names belonged to was replaced by the
platform inbox, and for a while the rule still subscribed to the retired names,
which meant a replay quietly stopped waking this sampler.

Storm posture (three layers):
1. SQS buffering + in-batch dedupe — one sample covers every event in the
   batch for a connector.
2. A per-connector debounce slot in DynamoDB — at most ~one sample/second
   fleet-wide per connector, with a single trailing resample (~2s) after each
   burst so the final drained state always publishes (see
   ``domain.queue_stats`` for the convergence argument).
3. The realtime transport coalesces per ``(channel, type, coalesceKey)``.

The 5-minute liveness probe samples the same gateway as a floor for paused or
quiet connectors. Failures never raise past a record — a bad connector must
not poison the batch, and the SQS trigger reports partial-batch failures: a
connector whose sample raised returns the message ids that asked for it in
``batchItemFailures`` so only those redeliver (samples are idempotent gauges).
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import publish_realtime
from shared_utilities.event_constants import EventSources

try:  # pragma: no cover - runtime path (domain layer unpacks at root)
    from domain.queue_stats import (
        DEBOUNCE_MS,
        QUEUE_STATS_MESSAGE_TYPE,
        TRAILING_DELAY_SECONDS,
        build_item_stats,
        build_realtime_payload,
        dedupe_targets,
        parse_trigger,
        tenant_channel,
    )
    from infra.queue_stats_gateway import (
        count_human_review,
        sample_depths,
        stamp_queue_stats,
        try_acquire_sample_slot,
        try_mark_trailing,
    )
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain.queue_stats import (
        DEBOUNCE_MS,
        QUEUE_STATS_MESSAGE_TYPE,
        TRAILING_DELAY_SECONDS,
        build_item_stats,
        build_realtime_payload,
        dedupe_targets,
        parse_trigger,
        tenant_channel,
    )
    from connectors.infra.queue_stats_gateway import (
        count_human_review,
        sample_depths,
        stamp_queue_stats,
        try_acquire_sample_slot,
        try_mark_trailing,
    )

logger = Logger()
tracer = Tracer()
metrics = Metrics()

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
HUMAN_REVIEW_TABLE = os.environ.get("HUMAN_REVIEW_TABLE", "")
#: The sampler's own SQS trigger queue — trailing markers self-requeue here.
TRIGGER_QUEUE_URL = os.environ.get("TRIGGER_QUEUE_URL", "")

_dynamodb: Any = None
_sqs: Any = None


def _ddb() -> Any:
    global _dynamodb  # noqa: PLW0603
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def _sqs_client() -> Any:
    global _sqs  # noqa: PLW0603
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def _iter_targets(event: dict[str, Any]):
    """Yield (tenant_id, connector_id, trailing, message_id) from the SQS batch.

    ``message_id`` is ``None`` for a direct (non-SQS) invocation.
    """
    records = event.get("Records")
    bodies: list[tuple[dict[str, Any], str | None]] = []
    if records:
        for r in records:
            try:
                bodies.append((json.loads(r.get("body", "{}")), r.get("messageId")))
            except (json.JSONDecodeError, TypeError):
                continue
    else:
        bodies.append((event, None))
    for body, message_id in bodies:
        target = parse_trigger(body)
        if target:
            yield (*target, message_id)


def _schedule_trailing(tenant_id: str, connector_id: str) -> None:
    """Self-requeue ONE delayed trailing marker for the connector (best-effort)."""
    if not TRIGGER_QUEUE_URL:
        return
    try:
        _sqs_client().send_message(
            QueueUrl=TRIGGER_QUEUE_URL,
            MessageBody=json.dumps(
                {"trailing": True, "tenant_id": tenant_id, "connector_id": connector_id}
            ),
            DelaySeconds=TRAILING_DELAY_SECONDS,
        )
    except Exception:  # noqa: BLE001 — the 5-min floor still converges without it
        logger.warning("Failed to schedule trailing resample", extra={"connector_id": connector_id})


def _sample_and_publish(
    connectors_table: Any,
    hr_table: Any,
    tenant_id: str,
    connector_id: str,
    item: dict[str, Any],
) -> None:
    """Sample live depths, stamp the item, publish the realtime gauge."""
    depths = sample_depths(_sqs_client(), item)
    stats = build_item_stats(
        queue_depth=depths["queue_depth"],
        sqs_dlq_depth=depths["sqs_dlq_depth"],
        lambda_dlq_depth=depths["lambda_dlq_depth"],
        human_review_pending=count_human_review(hr_table, tenant_id, connector_id),
        sampled_at=datetime.now(UTC).isoformat(),
    )
    stamp_queue_stats(connectors_table, tenant_id, connector_id, stats)
    publish_realtime(
        source=EventSources.CONNECTORS,
        tenant_id=tenant_id,
        channels=[tenant_channel(tenant_id)],
        message_type=QUEUE_STATS_MESSAGE_TYPE,
        payload=build_realtime_payload(connector_id, stats),
        coalesce_key=connector_id,
    )
    metrics.add_metric(name="QueueStatsSampled", unit=MetricUnit.Count, value=1)


def process_target(
    connectors_table: Any,
    hr_table: Any,
    tenant_id: str,
    connector_id: str,
    *,
    trailing: bool,
    now_ms: int | None = None,
) -> str:
    """Handle one deduped trigger. Returns the outcome for observability."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    # A trailing marker forces its sample (interval 0): it exists to capture
    # the post-burst state, so the debounce window must not swallow it.
    interval = 0 if trailing else DEBOUNCE_MS
    item = try_acquire_sample_slot(
        connectors_table, tenant_id, connector_id, now_ms=now_ms, interval_ms=interval
    )
    if item is not None:
        _sample_and_publish(connectors_table, hr_table, tenant_id, connector_id, item)
        return "sampled"
    if trailing:  # forced acquire can only fail if the item is gone
        return "skipped"
    if try_mark_trailing(connectors_table, tenant_id, connector_id):
        _schedule_trailing(tenant_id, connector_id)
        return "trailing_scheduled"
    return "debounced"


@tracer.capture_lambda_handler
@metrics.log_metrics
@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Entry point — dedupe the batch and sample each triggered connector.

    Returns the outcome counts plus ``batchItemFailures``: the SQS message ids behind
    every connector whose sample raised, so only those messages are redelivered.
    """
    if not CONNECTORS_TABLE:
        logger.error("CONNECTORS_TABLE not set — cannot sample queue stats")
        return {"sampled": 0}

    ddb = _ddb()
    connectors_table = ddb.Table(CONNECTORS_TABLE)
    hr_table = ddb.Table(HUMAN_REVIEW_TABLE) if HUMAN_REVIEW_TABLE else None

    triggers = list(_iter_targets(event))
    ids_by_connector: dict[tuple[str, str], list[str]] = {}
    for tenant_id, connector_id, _trailing, message_id in triggers:
        if message_id:
            ids_by_connector.setdefault((tenant_id, connector_id), []).append(message_id)

    outcomes: dict[str, int] = {}
    failures: list[dict[str, str]] = []
    for tenant_id, connector_id, trailing in dedupe_targets([t[:3] for t in triggers]):
        try:
            outcome = process_target(
                connectors_table, hr_table, tenant_id, connector_id, trailing=trailing
            )
        except Exception:  # noqa: BLE001 — one bad connector must not poison the batch
            logger.exception("Queue-stats sampling failed", extra={"connector_id": connector_id})
            outcome = "failed"
            failures.extend(
                {"itemIdentifier": m} for m in ids_by_connector.get((tenant_id, connector_id), [])
            )
        outcomes[outcome] = outcomes.get(outcome, 0) + 1

    logger.info("Queue-stats batch complete", extra=outcomes)
    return {**outcomes, "batchItemFailures": failures}
