"""Agent Fabric — outbox relay worker, pure decision.

The stream dispatcher forwards every outbox INSERT to this worker's
queue; the relay publishes each record to the deployment bus with
``publish_event`` and then stamps the source row's ``publishedAt`` so a redrive
can tell a published record from an unpublished one. "At least once" delivery is
the contract: a duplicate is dropped downstream by ``event_id``.

The decision here is pure: given one SQS message body carrying an outbox row,
produce the EventBridge-shaped event to publish and the key of the row to stamp.
No boto3, no clock — the handler owns the I/O.
"""

from __future__ import annotations

import json
from typing import Any

#: The agents event source every relayed event carries.
EVENT_SOURCE = "media-lake.agents"


def parse_outbox_body(body: str | dict[str, Any]) -> dict[str, Any]:
    """Parse one SQS message body into the outbox row it carries.

    The stream dispatcher forwards the DynamoDB NEW_IMAGE of the outbox row as
    the message body (already deserialised to a plain dict by the dispatcher).
    A JSON string body is parsed; a dict body is returned as-is. An unparseable
    body raises ``ValueError`` so the handler reports it for redelivery.
    """
    parsed = body if isinstance(body, dict) else json.loads(body)
    # The stream dispatcher forwards the DynamoDB stream record unchanged, so the
    # row is its NewImage in attribute-value form.
    image = (parsed.get("dynamodb") or {}).get("NewImage") if isinstance(parsed, dict) else None
    if isinstance(image, dict):
        from boto3.dynamodb.types import TypeDeserializer

        deserializer = TypeDeserializer()
        return {key: deserializer.deserialize(value) for key, value in image.items()}
    return parsed


def build_event(outbox_row: dict[str, Any]) -> dict[str, Any]:
    """Build the EventBridge-shaped event from an outbox row.

    An outbox row carries ``detail_type`` and ``detail``; the event is
    signed ``media-lake.agents``. The detail is copied so the relay never mutates
    the stored row.
    """
    detail_type = outbox_row.get("detail_type") or outbox_row.get("detailType")
    if not detail_type:
        raise ValueError("outbox row has no detail_type")
    detail = outbox_row.get("detail")
    if not isinstance(detail, dict):
        raise ValueError("outbox row has no detail object")
    return {
        "detail-type": detail_type,
        "source": EVENT_SOURCE,
        "detail": dict(detail),
    }


def stamp_published(outbox_row: dict[str, Any], *, published_at: str) -> dict[str, Any]:
    """Return the key + attribute to stamp ``publishedAt`` on the source row.

    The relay sets ``publishedAt`` on the outbox row after a successful publish
    so a redrive distinguishes a published row from an unpublished one.
    Returns the row's ``PK``/``SK`` and the ``publishedAt`` value; the handler
    turns it into one ``UpdateItem``.
    """
    pk = outbox_row.get("PK")
    sk = outbox_row.get("SK")
    if not pk or not sk:
        raise ValueError("outbox row carries no PK/SK to stamp publishedAt on")
    return {"PK": pk, "SK": sk, "published_at": published_at}


# -- A server's activity, projected from its audit records ------------

#: The audit types a server's activity lists.
_ACTIVITY_TYPES = ("registry_changed", "tool_called")
#: Entries are kept 30 days (interim; NFR design may tune it).
ACTIVITY_RETENTION_DAYS = 30


def activity_item(outbox_row: dict) -> dict | None:
    """The server-activity row an AgentAuditRecorded outbox row implies, or None.

    Keyed ``TENANT#{tenant}#SERVERACTIVITY#{serverId}`` /
    ``ACTIVITY#{occurredAt}#{eventId}``, so the route reads one partition
    newest first. A tool-call entry keeps the tool, the outcome and the time,
    never who called it.
    """
    from datetime import UTC, datetime

    if outbox_row.get("detail_type") != "AgentAuditRecorded":
        return None
    detail = outbox_row.get("detail") or {}
    kind = detail.get("audit_type")
    server_id = detail.get("server_id")
    tenant_id = detail.get("tenant_id") or outbox_row.get("tenant_id")
    if kind not in _ACTIVITY_TYPES or not server_id or not tenant_id:
        return None
    occurred = str(detail.get("occurred_at") or "")
    try:
        when = datetime.fromisoformat(occurred.replace("Z", "+00:00"))
    except ValueError:
        when = datetime.now(UTC)
    item = {
        "PK": f"TENANT#{tenant_id}#SERVERACTIVITY#{server_id}",
        "SK": f"ACTIVITY#{occurred}#{outbox_row.get('event_id') or detail.get('event_id')}",
        "record_type": "fabric_server_activity",
        "tenant_id": tenant_id,
        "server_id": server_id,
        "kind": kind,
        "occurred_at": occurred,
        "outcome": detail.get("outcome"),
        "ttl": int(when.timestamp()) + ACTIVITY_RETENTION_DAYS * 86400,
    }
    resource = str(detail.get("resource") or "")
    if kind == "tool_called":
        item["tool_id"] = resource
    else:
        item["performed_by"] = detail.get("performed_by")
        item["change"] = {"event": resource.split(":", 1)[0]} if resource else {}
    return {k: v for k, v in item.items() if v is not None}
