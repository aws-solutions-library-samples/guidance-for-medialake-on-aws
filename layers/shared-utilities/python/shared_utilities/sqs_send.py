"""Tenant-stamping SQS send helper — the only sanctioned way to enqueue a message.

Every message must carry its tenant id in ``MessageAttributes``. The reason is
downstream: when a message exhausts its retries and lands in a dead-letter queue,
the escalator has to file it under a tenant so the right operator can see it. If the
tenant id is not on the envelope the escalator has to guess from the body, and for
message shapes it does not recognise it cannot — those messages land in a
platform-only bucket, invisible to the tenant whose work was lost.

Stamping on the envelope rather than relying on the body is what makes attribution
work for *every* queue, including the ones whose payloads are third-party shapes
nobody controls (an EventBridge S3 notification, a partner webhook, a Step Functions
status change).

``tenant_id`` is a required argument with no default. A default would be a footgun:
the whole point is that a caller who does not know the tenant must be forced to
think about it rather than silently enqueue an unattributable message. When a
message genuinely has no tenant — platform-scoped infrastructure work — pass
:data:`PLATFORM_TENANT` explicitly, which records the decision instead of hiding it.
"""

from __future__ import annotations

import json
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.dlq_events import PLATFORM_SCOPE

logger = Logger(child=True)

__all__ = [
    "PLATFORM_TENANT",
    "TENANT_ATTRIBUTE",
    "build_message_attributes",
    "send_message",
    "send_message_batch",
]

#: The message-attribute name every queued message carries its tenant under.
TENANT_ATTRIBUTE = "tenant_id"

#: Explicit marker for genuinely untenanted, platform-scoped work. Passing this is a
#: recorded decision; omitting a tenant is not possible.
PLATFORM_TENANT = PLATFORM_SCOPE

# SQS caps a SendMessageBatch at 10 entries.
_MAX_BATCH_ENTRIES = 10

_client: Any = None


def _sqs() -> Any:
    """Lazily constructed module-level client, reused across warm invocations."""
    global _client
    if _client is None:
        _client = boto3.client("sqs")
    return _client


def build_message_attributes(
    tenant_id: str,
    extra: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """Build the ``MessageAttributes`` map with the tenant stamp applied.

    Extra attributes cannot displace the tenant stamp: the tenant is applied last so
    a caller-supplied ``tenant_id`` cannot overwrite the argument that was validated.

    Raises:
        ValueError: If ``tenant_id`` is empty. An unattributable message is exactly
            what this helper exists to prevent, so it fails at the send rather than
            surfacing later as a failed message nobody can see.
    """
    tenant = (tenant_id or "").strip()
    if not tenant:
        raise ValueError(
            "tenant_id is required when sending an SQS message; pass PLATFORM_TENANT "
            "for genuinely untenanted platform work"
        )

    attributes: dict[str, dict[str, str]] = {
        name: {"StringValue": str(value), "DataType": "String"}
        for name, value in (extra or {}).items()
        if name != TENANT_ATTRIBUTE
    }
    attributes[TENANT_ATTRIBUTE] = {"StringValue": tenant, "DataType": "String"}
    return attributes


def _serialise(body: Any) -> str:
    """Serialise a message body, accepting a pre-encoded string unchanged."""
    if isinstance(body, str):
        return body
    return json.dumps(body, default=str)


def send_message(
    queue_url: str,
    body: Any,
    *,
    tenant_id: str,
    attributes: dict[str, str] | None = None,
    delay_seconds: int = 0,
    group_id: str | None = None,
    deduplication_id: str | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Send one message with the tenant stamp applied.

    Args:
        queue_url: Destination queue URL.
        body: Message body. A ``str`` is sent as-is; anything else is JSON-encoded.
        tenant_id: Owning tenant, or :data:`PLATFORM_TENANT`. Required.
        attributes: Additional string message attributes.
        delay_seconds: SQS delivery delay (0-900).
        group_id: FIFO message group id.
        deduplication_id: FIFO deduplication id.
        client: Injected SQS client, for tests.

    Raises:
        ValueError: If ``tenant_id`` is empty or ``delay_seconds`` is out of range.
    """
    if not 0 <= delay_seconds <= 900:
        raise ValueError(f"delay_seconds must be between 0 and 900, got {delay_seconds}")

    kwargs: dict[str, Any] = {
        "QueueUrl": queue_url,
        "MessageBody": _serialise(body),
        "MessageAttributes": build_message_attributes(tenant_id, attributes),
    }
    if delay_seconds:
        kwargs["DelaySeconds"] = delay_seconds
    if group_id is not None:
        kwargs["MessageGroupId"] = group_id
    if deduplication_id is not None:
        kwargs["MessageDeduplicationId"] = deduplication_id

    return (client or _sqs()).send_message(**kwargs)


def send_message_batch(
    queue_url: str,
    messages: list[dict[str, Any]],
    *,
    tenant_id: str,
    client: Any = None,
) -> list[dict[str, Any]]:
    """Send messages in batches of ten, stamping each with the tenant.

    Each entry is ``{"body": ..., "attributes": {...}?, "delay_seconds": int?,
    "group_id": str?, "deduplication_id": str?}``. Entry ids are assigned
    positionally.

    Returns:
        The raw ``SendMessageBatch`` responses, one per batch. Partial failures are
        reported in each response's ``Failed`` list and are also logged — SQS
        returns HTTP 200 for a batch in which individual entries failed, so a caller
        that ignores ``Failed`` silently drops messages.
    """
    if not messages:
        return []

    sqs = client or _sqs()
    attributes_template = build_message_attributes(tenant_id)
    responses: list[dict[str, Any]] = []

    for offset in range(0, len(messages), _MAX_BATCH_ENTRIES):
        chunk = messages[offset : offset + _MAX_BATCH_ENTRIES]
        entries: list[dict[str, Any]] = []
        for index, message in enumerate(chunk):
            entry: dict[str, Any] = {
                "Id": str(offset + index),
                "MessageBody": _serialise(message.get("body")),
                "MessageAttributes": (
                    build_message_attributes(tenant_id, message["attributes"])
                    if message.get("attributes")
                    else dict(attributes_template)
                ),
            }
            if message.get("delay_seconds"):
                entry["DelaySeconds"] = message["delay_seconds"]
            if message.get("group_id") is not None:
                entry["MessageGroupId"] = message["group_id"]
            if message.get("deduplication_id") is not None:
                entry["MessageDeduplicationId"] = message["deduplication_id"]
            entries.append(entry)

        response = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
        failed = response.get("Failed") or []
        if failed:
            logger.warning(
                "SQS batch send had failed entries",
                extra={
                    "queueUrl": queue_url,
                    "failedCount": len(failed),
                    "failedIds": [item.get("Id") for item in failed],
                },
            )
        responses.append(response)

    return responses
