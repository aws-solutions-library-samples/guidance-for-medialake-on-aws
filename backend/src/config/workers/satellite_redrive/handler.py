"""Satellite Redrive Worker — replays failed forwarding events from DLQ.

Scheduled Lambda (every 5 min) deployed in each satellite region. Reads
messages from the forwarding DLQ and replays them to the primary
EventBridge bus with exponential backoff.

Backoff schedule based on ``ApproximateReceiveCount``:
  attempt 1 → 30s, attempt 2 → 60s, attempt 3 → 120s,
  attempt 4 → 300s, attempt 5 → 900s.
Messages exceeding 5 attempts are logged and discarded.

"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.events import publish_detail

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DLQ_QUEUE_URL = os.environ.get("DLQ_QUEUE_URL", "")
#: The PRIMARY Region's CLASSIC app bus. Deliberately classic even where the primary
#: runs EventsV2: a V2 bus-to-bus target must be in the subscriber's own account, and
#: satellites may sit in Regions without EventsV2. Events forwarded here reach classic
#: rules directly and do NOT reach V2 subscribers; see
#: ``openwiki/concepts/event-driven-architecture.md`` before changing this. ``publish_detail`` keeps a named non-app bus on
#: the classic transport.
TARGET_BUS_ARN = os.environ.get("TARGET_BUS_ARN", "")

MAX_RETRIES = 5

# Exponential backoff schedule in seconds: 30s, 1m, 2m, 5m, 15m
BACKOFF_SCHEDULE: list[int] = [30, 60, 120, 300, 900]

# Maximum messages to receive per poll iteration
BATCH_SIZE = 10

# Maximum poll iterations per invocation to stay within Lambda timeout
MAX_POLL_ITERATIONS = 50


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_backoff_delay(attempt: int) -> int:
    """Return the backoff delay in seconds for the given attempt number.

    ``attempt`` is 1-based (first receive = 1).  The schedule is:
      1 → 30s, 2 → 60s, 3 → 120s, 4 → 300s, 5 → 900s.
    Attempts beyond the schedule length use the last value.
    """
    idx = max(0, attempt - 1)
    if idx < len(BACKOFF_SCHEDULE):
        return BACKOFF_SCHEDULE[idx]
    return BACKOFF_SCHEDULE[-1]


def should_discard(attempt: int) -> bool:
    """Return True when the message has exceeded the maximum retry count."""
    return attempt > MAX_RETRIES


def _parse_event_body(raw_body: str) -> dict[str, Any]:
    """Parse the SQS message body into an EventBridge-style event dict.

    The DLQ message body may be a raw EventBridge event JSON or a
    wrapper with nested ``detail`` / ``detail-type`` fields.
    """
    try:
        return json.loads(raw_body)
    except (json.JSONDecodeError, TypeError):
        logger.warning("Failed to parse DLQ message body")
        return {}


class ReplayRejectedError(RuntimeError):
    """The primary bus did not accept the replayed entry."""


@tracer.capture_method
def _replay_event(events_client: Any, event_body: dict[str, Any]) -> None:
    """Put a single event back onto the primary EventBridge bus.

    Re-emission: the stored event's own envelope (``event_id``, ``timestamp``,
    ``correlation_id``) is preserved so consumers de-duplicate against the
    original; the shared publisher only fills envelope fields the stored
    event lacks. A transport failure OR an entry EventBridge rejected
    (``FailedEntryCount > 0``, invisible to the old raw ``put_events`` call)
    raises so the caller keeps the message in the DLQ instead of deleting it.
    """
    source = event_body.get("source", "media-lake.satellite")
    detail_type = event_body.get("detail-type", "Unknown")
    detail = event_body.get("detail", {})

    # detail may already be a dict or a JSON string
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except (json.JSONDecodeError, TypeError):
            detail = {"raw": detail}
    if not isinstance(detail, dict):
        detail = {"raw": detail}

    event_id = publish_detail(
        source,
        detail_type,
        detail,
        event_bus_name=TARGET_BUS_ARN,
        client=events_client,
    )
    if event_id is None:
        raise ReplayRejectedError(f"{source}/{detail_type} not accepted by primary bus")


@tracer.capture_method
def _process_messages(sqs_client: Any, events_client: Any) -> dict[str, int]:
    """Poll the DLQ and replay eligible messages.

    Returns a summary dict with counts of replayed, discarded, and failed
    messages.
    """
    replayed = 0
    discarded = 0
    failed = 0

    for _ in range(MAX_POLL_ITERATIONS):
        resp = sqs_client.receive_message(
            QueueUrl=DLQ_QUEUE_URL,
            MaxNumberOfMessages=BATCH_SIZE,
            WaitTimeSeconds=1,
            AttributeNames=["ApproximateReceiveCount"],
        )
        messages = resp.get("Messages", [])
        if not messages:
            break

        for msg in messages:
            message_id = msg.get("MessageId", "unknown")
            receipt_handle = msg["ReceiptHandle"]
            receive_count = int(msg.get("Attributes", {}).get("ApproximateReceiveCount", "1"))

            try:
                if should_discard(receive_count):
                    logger.warning(
                        "Max retries exceeded, discarding message",
                        extra={
                            "message_id": message_id,
                            "receive_count": receive_count,
                        },
                    )
                    sqs_client.delete_message(QueueUrl=DLQ_QUEUE_URL, ReceiptHandle=receipt_handle)
                    discarded += 1
                    continue

                # Check backoff — if not enough time has passed, change
                # visibility timeout so the message reappears later.
                delay = get_backoff_delay(receive_count)
                if delay > 0 and receive_count > 1:
                    # Use visibility timeout to implement backoff.
                    # The message will become visible again after ``delay``
                    # seconds, effectively deferring the next attempt.
                    sqs_client.change_message_visibility(
                        QueueUrl=DLQ_QUEUE_URL,
                        ReceiptHandle=receipt_handle,
                        VisibilityTimeout=delay,
                    )
                    logger.info(
                        "Deferring message with backoff",
                        extra={
                            "message_id": message_id,
                            "receive_count": receive_count,
                            "delay_seconds": delay,
                        },
                    )
                    continue

                event_body = _parse_event_body(msg.get("Body", "{}"))
                if not event_body:
                    logger.warning(
                        "Empty event body, discarding",
                        extra={"message_id": message_id},
                    )
                    sqs_client.delete_message(QueueUrl=DLQ_QUEUE_URL, ReceiptHandle=receipt_handle)
                    discarded += 1
                    continue

                _replay_event(events_client, event_body)

                # Delete from DLQ on successful replay
                sqs_client.delete_message(QueueUrl=DLQ_QUEUE_URL, ReceiptHandle=receipt_handle)
                replayed += 1
                logger.info(
                    "Replayed DLQ message",
                    extra={
                        "message_id": message_id,
                        "receive_count": receive_count,
                    },
                )

            except Exception:
                failed += 1
                logger.exception(
                    "Failed to process DLQ message",
                    extra={"message_id": message_id},
                )

    return {"replayed": replayed, "discarded": discarded, "failed": failed}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Scheduled Lambda handler — redrive forwarding DLQ messages.

    Invoked every 5 minutes by EventBridge Scheduler in the satellite
    region. Polls the forwarding DLQ, replays events to the primary bus
    with exponential backoff, and discards messages that exceed the
    maximum retry count.
    """
    if not DLQ_QUEUE_URL:
        logger.error("DLQ_QUEUE_URL not configured")
        return {"status": "error", "reason": "DLQ_QUEUE_URL not set"}

    if not TARGET_BUS_ARN:
        logger.error("TARGET_BUS_ARN not configured")
        return {"status": "error", "reason": "TARGET_BUS_ARN not set"}

    sqs_client = boto3.client("sqs")
    events_client = boto3.client("events")

    summary = _process_messages(sqs_client, events_client)

    metrics.add_metric(
        name="SatelliteRedriveReplayed",
        unit=MetricUnit.Count,
        value=summary["replayed"],
    )
    metrics.add_metric(
        name="SatelliteRedriveDiscarded",
        unit=MetricUnit.Count,
        value=summary["discarded"],
    )
    metrics.add_metric(
        name="SatelliteRedriveFailed",
        unit=MetricUnit.Count,
        value=summary["failed"],
    )

    logger.info("Redrive complete", extra=summary)
    return {"status": "ok", **summary}
