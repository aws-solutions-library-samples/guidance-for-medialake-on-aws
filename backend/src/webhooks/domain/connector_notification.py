"""Connector endpoints: a TAMS store webhook delivery → one hint on the connector's queue.

Pure (no AWS imports). The ingress calls :func:`build_hint` after the store's key is
verified and :func:`build_message` / :func:`deduplication_id` to send it
(the design notes).

A hint is a reason to observe a source, never data the worker trusts: the worker
re-reads the store. So only five fields are taken from the body, each is validated, and
nothing else in it (the segment's URLs, a Flow's tags) is read or forwarded. The tenant,
connector and queue come from the endpoint record; a body that names another tenant or
connector changes nothing.

The validator must accept every body the store really sends: the sample treats any
final non-2xx as an error, so a ``422`` on a legitimate delivery marks the store
webhook ``error`` until the next repair.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .mapping import MappingError, apply_mapping
from .models import Endpoint, EndpointMapping

__all__ = [
    "CONNECTOR_HINT_MAPPING",
    "CONNECTOR_KEY_HEADER",
    "CONNECTOR_SECRET_REF",
    "DELETED_DEDUPE_WINDOW_SECONDS",
    "GROUP_BUCKETS",
    "MAX_OBJECT_NAME_BYTES",
    "Hint",
    "NotificationInvalid",
    "SUBSCRIBED_EVENT_TYPES",
    "build_hint",
    "build_message",
    "deduplication_id",
    "group_bucket",
    "has_control_character",
    "received_at_wire",
]

#: The secret ref and header of a connector endpoint's system-assigned ``bearer`` policy:
#: the TAMS webhook standard's ``api_key_name`` / ``api_key_value`` header key.
CONNECTOR_SECRET_REF = "tams-key"  # lambda-security: not-a-secret (the name of a secret ref)
CONNECTOR_KEY_HEADER = "x-api-key"

#: The eight store events the connector subscribes to: every event type the TAMS
#: webhook standard defines (live-source; ``flows/created``
#: and ``sources/created`` joined the six of the).
SUBSCRIBED_EVENT_TYPES = frozenset(
    {
        "flows/created",
        "sources/created",
        "flows/segments_added",
        "flows/segments_deleted",
        "flows/updated",
        "flows/deleted",
        "sources/updated",
        "sources/deleted",
    }
)

#: The fixed, system-assigned mapping of a connector endpoint. Every
#: delivery shape yields at least one of ``flow_id`` and ``source_id``.
CONNECTOR_HINT_MAPPING = EndpointMapping(
    params={
        "event_type": "event_type",
        "event_timestamp": "event_timestamp",
        "flow_id": "event.flow_id || event.flow.id",
        "source_id": "event.source_id || event.source.id || event.flow.source_id",
        "timerange": "event.timerange || event.segments[-1].timerange",
    }
)

#: A retention run sends one ``segments_deleted`` per segment; the queue keeps at most
#: one message per Flow per window.
DELETED_DEDUPE_WINDOW_SECONDS = 10

_MAX_TIMESTAMP_CHARS = 40
_MAX_TIMERANGE_CHARS = 64
_TAMS_ID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
#: RFC 3339 date-time (the EventBridge ``time`` the store's delivery sends).
_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d{1,9})?([Zz]|[+-]\d{2}:\d{2})$")
#: The TAMS timerange grammar, identical to the contract schema's.
_TIMERANGE = re.compile(
    r"^[\[(]?(-?(0|[1-9][0-9]*):(0|[1-9][0-9]{0,8}))?(_)?"
    r"(-?(0|[1-9][0-9]*):(0|[1-9][0-9]{0,8}))?[\])]?$"
)


class NotificationInvalid(ValueError):
    """The delivery cannot become a hint. ``code`` is stable and safe for logs."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Hint:
    event_type: str
    event_timestamp: str | None
    flow_id: str | None
    source_id: str | None
    timerange: str | None

    def to_wire(self) -> dict[str, Any]:
        return {
            "eventType": self.event_type,
            "eventTimestamp": self.event_timestamp,
            "flowId": self.flow_id,
            "sourceId": self.source_id,
            "timerange": self.timerange,
        }


def _optional_str(value: Any, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise NotificationInvalid(code)
    return value


def _valid_timestamp(value: str) -> bool:
    if len(value) > _MAX_TIMESTAMP_CHARS or not _RFC3339.match(value):
        return False
    try:  # the regex fixes the shape; this rejects a 13th month or a 32nd day
        datetime.strptime(value[:19].replace("t", "T"), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return False
    return True


def build_hint(body: bytes, content_type: str) -> Hint:
    """Map and validate one delivery body.

    Raises:
        NotificationInvalid: with code of the first rule that fails.
    """
    if "json" not in (content_type or "").lower():
        raise NotificationInvalid("body_not_json")
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise NotificationInvalid("body_not_json") from None
    if not isinstance(document, dict):
        raise NotificationInvalid("body_not_json")
    try:
        mapped = apply_mapping(CONNECTOR_HINT_MAPPING, body, content_type).params
    except MappingError as exc:
        # ``mapping_failed`` / ``mapping_too_large``: a body of a shape no store sends.
        raise NotificationInvalid(exc.code) from None

    event_type = mapped.get("event_type")
    if not isinstance(event_type, str) or event_type not in SUBSCRIBED_EVENT_TYPES:
        raise NotificationInvalid("event_type_not_subscribed")

    timestamp = _optional_str(mapped.get("event_timestamp"), "timestamp_invalid")
    if timestamp is not None and not _valid_timestamp(timestamp):
        raise NotificationInvalid("timestamp_invalid")

    flow_id = _optional_str(mapped.get("flow_id"), "id_invalid")
    source_id = _optional_str(mapped.get("source_id"), "id_invalid")
    for value in (flow_id, source_id):
        if value is not None and not _TAMS_ID.match(value):
            raise NotificationInvalid("id_invalid")
    if flow_id is None and source_id is None:
        raise NotificationInvalid("subject_missing")

    timerange = _optional_str(mapped.get("timerange"), "timerange_invalid")
    if timerange is not None and (
        len(timerange) > _MAX_TIMERANGE_CHARS or not _TIMERANGE.match(timerange)
    ):
        raise NotificationInvalid("timerange_invalid")

    return Hint(
        event_type=event_type,
        event_timestamp=timestamp,
        flow_id=flow_id,
        source_id=source_id,
        timerange=timerange,
    )


#: Object-store profiles spread one connector over this many FIFO message groups.
GROUP_BUCKETS = 64
#: Most bytes of an object name or blob address a hint carries (the stores' own limit).
MAX_OBJECT_NAME_BYTES = 1024


def group_bucket(text: str) -> str:
    """``0`` to ``63``, from the first byte of SHA-256 of ``text`` (stable, uniform)."""
    return str(hashlib.sha256(text.encode("utf-8")).digest()[0] % GROUP_BUCKETS)


def has_control_character(text: str) -> bool:
    """``True`` for any C0/C1 control character, DEL, or a lone surrogate in ``text``."""
    return any(unicodedata.category(ch) in ("Cc", "Cs") for ch in text)


def received_at_wire(received: datetime) -> str:
    return received.astimezone(UTC).isoformat().replace("+00:00", "Z")


def build_message(
    *, endpoint: Endpoint, delivery_id: str, received: datetime, hint: Hint
) -> dict[str, Any]:
    """The ``tams.notification`` message (``contracts/webhooks/connector-notification``).

    Tenant and connector come from the endpoint record only.
    """
    return {
        "v": 1,
        "kind": "tams.notification",
        "deliveryId": delivery_id,
        "endpointId": endpoint.endpoint_id,
        "tenantId": endpoint.tenant_id,
        "connectorId": endpoint.target.connector_id,
        "receivedAt": received_at_wire(received),
        "hint": hint.to_wire(),
    }


def deduplication_id(*, endpoint_id: str, hint: Hint, body: bytes, received: datetime) -> str:
    """The FIFO ``MessageDeduplicationId`` (64 hex characters, under SQS's 128).

    ``segments_deleted``: one per Flow per :data:`DELETED_DEDUPE_WINDOW_SECONDS`, so a
    retention run's burst collapses (every observe re-reads the store's first segments,
    so a dropped hint loses nothing). Every other event: the endpoint and the raw body,
    so the store's retries of one request collapse inside SQS's 5-minute window.
    """
    if hint.event_type == "flows/segments_deleted" and hint.flow_id:
        window = int(received.timestamp()) // DELETED_DEDUPE_WINDOW_SECONDS
        basis = f"{endpoint_id}|segments_deleted|{hint.flow_id}|{window}".encode()
    else:
        basis = endpoint_id.encode() + b"|" + body
    return hashlib.sha256(basis).hexdigest()
