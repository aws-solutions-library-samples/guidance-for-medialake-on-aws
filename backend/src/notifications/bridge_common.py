"""Shared plumbing for the six notification bridges.

Every bridge does the same three things around its own business logic: unwrap
an incoming record (direct EventBridge invocation or an SQS-wrapped envelope),
deliver one notification per recipient, and report what happened. The shared
code guarantees two things every bridge needs:

* a failed delivery is never counted as delivered; and
* an exception is never turned into success, so the retry and dead-letter
  layers always see the failure.

The bridge delivers the notification in process through :mod:`delivery`
(idempotent persist + realtime push). There is no ``NotificationRequested``
bus event: an in-domain event bus hop would be an unfiltered ingress any
``PutEvents`` holder could use. A transient delivery failure RAISES so the
handler fails the SOURCE record and the buffered consumer retries only it.

``source_event_id`` is the stable identity of the source occurrence that the
idempotent write in :mod:`delivery` keys on. It is derived from the platform
envelope's ``detail.event_id`` (stamped once by the publisher) together with
``source`` and ``detail-type``, NOT from the EventBridge envelope ``id``: a bus
assigns that id per bus, so one occurrence carries a different envelope id on the
EventsV2 bus and on the classic bus behind the V2 → classic bridge. Keyed on the
envelope id, an event in flight on both paths while a consumer moves to V2 would
notify twice (defect E-4). ``source`` and ``detail-type`` are part of the key
because a forwarding worker keeps its upstream ``event_id`` on the event it
re-emits, so ``event_id`` alone does not tell two occurrences apart. An
event without ``detail.event_id`` (not published by the platform helpers) falls
back to the envelope ``id``. A record with neither is refused rather than
guessed — a bridge republishing after a partial fan-out would mint a NEW id, so
guessing would defeat the dedup.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from shared_utilities.event_groups import deduplication_id

from models import NotificationPriority, NotificationType

logger = Logger(child=True)

#: Contract version stamped on every request this module emits.
SCHEMA_VERSION = 1


class BridgePublishError(RuntimeError):
    """At least one notification for a source record could not be delivered.

    Raised (not swallowed) so the invocation fails and the source record is
    redelivered (Lambda's async retry, or the SQS redrive when the consumer is
    buffered); the idempotent write in :mod:`delivery` makes re-delivering the
    already-handled recipients a no-op.
    """


@dataclass(frozen=True)
class SourceEvent:
    """One unwrapped incoming event, whatever transport delivered it."""

    source_event_id: str
    source_event_time: str
    detail_type: str
    detail: dict[str, Any]
    #: SQS message id when the record came through a queue; what a handler must
    #: return in ``batchItemFailures`` to retry only this record.
    sqs_message_id: str | None = None


def unwrap_records(event: dict[str, Any]) -> list[SourceEvent | None]:
    """Turn a Lambda event into the source events it carries.

    Handles a direct EventBridge invocation (the event IS the envelope), an SQS
    batch (each ``Records[].body`` is a JSON envelope) and the bare-detail shape
    the dev scheduler sends. A record that cannot be unwrapped yields ``None`` in
    its position so the caller can count and (for SQS) fail exactly that one.
    """
    records = event.get("Records")
    if records is None:
        return [_unwrap_envelope(event, sqs_message_id=None)]

    out: list[SourceEvent | None] = []
    for record in records:
        if "body" in record:
            try:
                envelope = json.loads(record["body"])
            except (TypeError, ValueError):
                logger.warning("SQS record body is not JSON; refusing record")
                out.append(None)
                continue
            out.append(_unwrap_envelope(envelope, sqs_message_id=record.get("messageId")))
        else:
            out.append(_unwrap_envelope(record, sqs_message_id=None))
    return out


def _occurrence_id(envelope: dict[str, Any], detail_type: str, detail: Any) -> str:
    """Bus-independent id of one source occurrence (module docstring, E-4)."""
    event_id = detail.get("event_id") if isinstance(detail, dict) else None
    if event_id:
        return deduplication_id(str(envelope.get("source") or ""), detail_type, str(event_id))
    return str(envelope.get("id") or "")


def _unwrap_envelope(envelope: dict[str, Any], *, sqs_message_id: str | None) -> SourceEvent | None:
    detail_type = envelope.get("detail-type") or envelope.get("detailType") or ""
    detail = envelope.get("detail")
    if not isinstance(detail, dict):
        detail = envelope if detail_type else None
    source_event_id = _occurrence_id(envelope, detail_type, detail)
    source_event_time = envelope.get("time") or ""
    if not detail_type or detail is None:
        logger.warning("Record has no detail-type/detail; refusing record")
        return None
    if not source_event_id:
        # Mandatory: see module docstring. Refuse, never guess.
        logger.warning(
            "Record has no EventBridge id; refusing record",
            extra={"detail_type": detail_type},
        )
        return None
    if not source_event_time:
        # ``time`` is always present on a real EventBridge envelope. Fall back
        # to the detail's own envelope timestamp (the shared publisher stamps
        # one) before giving up.
        source_event_time = str(detail.get("timestamp") or "")
    if not source_event_time:
        logger.warning("Record has no time; refusing record", extra={"detail_type": detail_type})
        return None
    return SourceEvent(
        source_event_id=str(source_event_id),
        source_event_time=str(source_event_time),
        detail_type=str(detail_type),
        detail=detail,
        sqs_message_id=sqs_message_id,
    )


def publish_notification_request(
    *,
    bus_name: str,  # noqa: ARG001 — kept for signature stability; no bus hop remains
    source: SourceEvent,
    tenant_id: str,
    recipient_user_id: str,
    notification_type: NotificationType,
    priority: NotificationPriority,
    title: str,
    body: str,
    action_url: str | None,
    metadata: dict[str, Any],
    correlation_id: str | None,
    group_key: str | None = None,
    actions: list[dict[str, Any]] | None = None,
    client: Any = None,  # noqa: ARG001 — kept for signature stability
    metrics: Any = None,
) -> bool:
    """Deliver one notification to one recipient, in process.

    Despite the historical name there is no publish: the request is built and
    handed to :func:`delivery.deliver`, which persists it idempotently and pushes
    the realtime toast. ``bus_name``/``client`` are accepted and ignored so the six
    bridges' call sites did not have to change when the bus hop was removed.

    Returns ``True`` for a delivered, duplicate OR filtered outcome — all three
    mean "this recipient is handled". Raises on a transient persistence failure
    so the caller fails the source record and the buffered consumer retries it.
    """
    from delivery import deliver
    from models import NotificationAction, NotificationRequest

    request = NotificationRequest(
        schema_version=SCHEMA_VERSION,
        tenant_id=tenant_id,
        recipient_user_id=recipient_user_id,
        notification_type=notification_type,
        source_event_id=source.source_event_id,
        source_event_time=source.source_event_time,
        priority=priority,
        title=title,
        body=body,
        action_url=action_url,
        actions=[NotificationAction.model_validate(a) for a in actions] if actions else None,
        metadata=dict(metadata),
        group_key=group_key,
    )
    if correlation_id:
        request.metadata = {**(request.metadata or {}), "correlation_id": correlation_id}
    deliver(request, metrics=metrics)
    return True


def require_bus_name(bus_name: str) -> str:
    """Fail loudly on missing configuration.

    Returning ``{"statusCode": 500}`` from an asynchronous Lambda is a SUCCESS
    as far as every retry and dead-letter mechanism is concerned. Raise instead
    so a misconfigured deployment is visible on the first invocation.
    """
    if not bus_name:
        raise RuntimeError("EVENT_BUS_NAME is not configured")
    return bus_name


def run_batch(
    event: dict[str, Any],
    *,
    bus_name: str,
    process: Any,
    metrics: Any,
) -> dict[str, Any]:
    """Drive one bridge invocation with the SQS partial-batch contract.

    For each unwrapped record: a ``None`` (unparseable / id-less) is a poison
    record — refused and counted, never retried. A ``BridgePublishError`` (or any
    other exception) from ``process`` is transient: if the record came through
    SQS it is reported in ``batchItemFailures`` so ONLY that record is
    redelivered; on a direct invocation the only way to retry is to re-raise.

    ``process(source, bus_name)`` returns the number of notifications published
    for that record (an int, or a dict with a ``published`` key).
    """
    processed = 0
    published = 0
    recipients = 0
    refused = 0
    batch_item_failures: list[dict[str, str]] = []

    for source in unwrap_records(event):
        if source is None:
            refused += 1
            continue
        try:
            result = process(source=source, bus_name=bus_name)
        except Exception:  # noqa: BLE001 — transient; retry this record only
            logger.exception(
                "Bridge record failed; it will be retried",
                extra={
                    "detail_type": source.detail_type,
                    "source_event_id": source.source_event_id,
                    "sqs_message_id": source.sqs_message_id,
                },
            )
            if source.sqs_message_id is None:
                raise
            batch_item_failures.append({"itemIdentifier": source.sqs_message_id})
            continue
        processed += 1
        if isinstance(result, dict):
            published += int(result.get("published", 0))
            recipients += int(result.get("recipients", 0))
        else:
            published += int(result or 0)

    if refused:
        metrics.add_metric(name="BridgeRecordsRefused", unit="Count", value=refused)
    if batch_item_failures:
        metrics.add_metric(
            name="BridgeRecordsRetried", unit="Count", value=len(batch_item_failures)
        )
    return {
        "statusCode": 200,
        "processed": processed,
        "recipients": recipients,
        "published": published,
        "refused": refused,
        "batchItemFailures": batch_item_failures,
    }
