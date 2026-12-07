"""Generic realtime WebSocket fanout consumer (generalized channel transport).

Consumes ``RealtimePublishRequested`` envelopes from the central EventBridge
bus — published by ANY domain via ``shared_utilities.events.publish_realtime``
— and fans each message out to the WebSocket connections subscribed to its
channels. One Lambda and one rule serve every domain, so adding a live surface
adds no code to the transport.

Storm protection (two layers, both here):
- The EventBridge rule targets an SQS buffer consumed in batches (infra), so a
  producer flood becomes batched invocations instead of unbounded concurrency.
- Within each batch, messages carrying a ``coalesce_key`` collapse latest-wins
  per ``(channel, type, coalesce_key)`` (``coalesce_messages``), so a burst of
  gauge updates delivers one frame per key per batch.

Payload lens: the envelope producer scopes its own payload per channel (the
``publish_realtime`` contract), so fan-out uses an identity shape — no
executions-lens stripping (see ``fanout.fan_out``'s ``shape`` parameter).
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from transport.envelope import EnvelopeMessage, coalesce_messages, parse_publish_envelope
from transport.fanout import fan_out
from transport.registry import ChannelRegistry

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_apigw: Any = None
_registry: ChannelRegistry | None = None


def _get_apigw() -> Any:
    """API Gateway Management API client (wss endpoint → https management URL)."""
    global _apigw  # noqa: PLW0603
    if _apigw is None:
        endpoint = os.environ.get("WEBSOCKET_ENDPOINT", "")
        _apigw = boto3.client(
            "apigatewaymanagementapi",
            endpoint_url=endpoint.replace("wss://", "https://"),
        )
    return _apigw


def _get_registry() -> ChannelRegistry:
    global _registry  # noqa: PLW0603
    if _registry is None:
        _registry = ChannelRegistry()
    return _registry


def _identity_shape(_channel: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Envelope payloads are producer-scoped — deliver as-is (no lens strip)."""
    return payload


def _iter_envelope_details(event: dict[str, Any]):
    """Yield ``(record_id, detail)`` for each ``RealtimePublishRequested`` in the event.

    The production path is EventBridge rule → SQS buffer → this Lambda (each SQS
    record body is the full EventBridge event); ``record_id`` is the record's
    ``messageId``, the identifier Lambda expects in ``batchItemFailures``. Direct
    EventBridge invoke (tests, ad-hoc redrives) yields ``record_id=None``.

    A body that is not JSON or not this detail type can never be delivered, so it
    is skipped rather than retried.
    """
    records = event.get("Records")
    if records:
        for r in records:
            try:
                body = json.loads(r.get("body", "{}"))
            except (json.JSONDecodeError, TypeError):
                metrics.add_metric(
                    name="RealtimeEnvelopeUnreadable", unit=MetricUnit.Count, value=1
                )
                continue
            detail_type = body.get("detail-type") or body.get("detailType") or ""
            if detail_type == "RealtimePublishRequested":
                yield r.get("messageId"), body.get("detail", {})
    else:
        detail_type = event.get("detail-type") or event.get("detailType") or ""
        if detail_type == "RealtimePublishRequested":
            yield None, event.get("detail", {})


def _deliver(messages: list[EnvelopeMessage]) -> tuple[int, list[EnvelopeMessage]]:
    """Fan a coalesced batch out to channel subscribers.

    Returns ``(sends, failed)``: the successful socket writes, and the messages
    that must be retried — the subscription lookup failed, or at least one live
    connection could not be written for a reason other than being gone. A stale
    (gone) connection is cleaned up, not retried.
    """
    registry = _get_registry()
    apigw = _get_apigw()
    total = 0
    failed: list[EnvelopeMessage] = []

    def _send(connection_id: str, shaped: dict[str, Any]) -> None:
        # Raises on a stale connection so fan_out routes it to on_stale.
        apigw.post_to_connection(
            ConnectionId=connection_id, Data=json.dumps(shaped, default=str).encode("utf-8")
        )

    for msg in messages:
        try:
            conn_ids = registry.list_channel_connections(msg.tenant, msg.channel)
        except Exception:  # noqa: BLE001 — reported per message, not per batch
            logger.exception("Realtime subscription lookup failed", extra={"channel": msg.channel})
            failed.append(msg)
            continue
        if not conn_ids:
            continue

        def _on_stale(conn_id: str, _tenant: str = msg.tenant, _channel: str = msg.channel) -> None:
            try:
                registry.unsubscribe(_tenant, _channel, conn_id)
            except Exception:  # noqa: BLE001 — cleanup is best-effort
                logger.debug("Stale-connection cleanup failed", extra={"conn": conn_id})

        send_failed: list[str] = []
        total += fan_out(
            msg.channel,
            # Merge payload FIRST so the authoritative envelope type cannot be
            # overridden by a producer that happens to put a ``type`` in payload.
            {**msg.payload, "type": msg.type},
            conn_ids,
            send=_send,
            on_stale=_on_stale,
            shape=_identity_shape,
            on_failure=lambda conn_id, _exc, _failed=send_failed: _failed.append(conn_id),
        )
        if send_failed:
            failed.append(msg)
    return total, failed


@tracer.capture_lambda_handler
@metrics.log_metrics
@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Parse, coalesce and fan out; report the SQS records whose delivery failed.

    Partial-batch contract (``ReportBatchItemFailures`` on the event source): a
    record is listed in ``batchItemFailures`` when any message it produced failed,
    so Lambda redelivers that record alone and deletes the rest. A coalesced-away
    message is superseded by the newer one that won its slot, so only the winner's
    record is retried. A retried record is fanned out again in full, so a
    connection that received it the first time can receive it twice; a duplicate
    frame is preferred to a lost one.

    Invoked directly (no ``Records``), any failure raises so the invoker retries.
    """
    parsed: list[EnvelopeMessage] = []
    source: dict[int, str | None] = {}
    for record_id, detail in _iter_envelope_details(event):
        for msg in parse_publish_envelope(detail):
            parsed.append(msg)
            source[id(msg)] = record_id

    coalesced = coalesce_messages(parsed)
    if parsed:
        metrics.add_metric(
            name="RealtimeEnvelopeMessages", unit=MetricUnit.Count, value=len(parsed)
        )
    dropped = len(parsed) - len(coalesced)
    if dropped > 0:
        metrics.add_metric(name="RealtimeCoalescedDropped", unit=MetricUnit.Count, value=dropped)

    delivered, failed = _deliver(coalesced)
    failed_records = list(dict.fromkeys(source[id(msg)] for msg in failed))
    if failed:
        metrics.add_metric(name="RealtimeDeliveryFailed", unit=MetricUnit.Count, value=len(failed))
    logger.info(
        "Realtime envelope fanout complete",
        extra={
            "parsed": len(parsed),
            "coalesced": len(coalesced),
            "sends": delivered,
            "failed_messages": len(failed),
            "failed_records": len(failed_records),
        },
    )

    if "Records" not in event:
        if failed:
            raise RuntimeError(f"Realtime delivery failed for {len(failed)} message(s)")
        return {"batchItemFailures": []}
    return {
        "batchItemFailures": [
            {"itemIdentifier": record_id} for record_id in failed_records if record_id
        ]
    }
