"""Box connector endpoints: a Box V2 webhook delivery → one hint on the connector's queue.

Pure (no AWS imports). The ingress calls :func:`build_hint` after the delivery's
signature is verified, then :func:`build_message` and :func:`deduplication_id` to send it.

A hint is a reason to observe a folder, never data the worker trusts: the worker
re-reads Box. So only six fields are taken from the body, each validated, and nothing
else in it (file names, paths, the acting user, the file's hash) is read or forwarded.
The tenant, connector and queue come from the endpoint record; a body that names another
tenant or connector changes nothing.

The validator must accept every body Box really sends: a non-2xx marks the delivery
failed and Box retries, then disables the webhook. So a trigger Box can send that is
not in :data:`SUBSCRIBED_TRIGGERS` is the only body refused (``trigger_not_subscribed``),
and the two triggers that carry no file or folder never fail on their ``source``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .connector_notification import NotificationInvalid, _valid_timestamp, received_at_wire
from .mapping import MappingError, apply_mapping
from .models import Endpoint, EndpointMapping

__all__ = [
    "BOX_HINT_MAPPING",
    "BOX_KIND",
    "BOX_PRIMARY_REF",
    "BOX_SECONDARY_REF",
    "SUBSCRIBED_TRIGGERS",
    "BoxHint",
    "build_hint",
    "build_message",
    "deduplication_id",
]

BOX_KIND = "box.notification"

#: The endpoint's secret refs, one per signing key, both read from the Box
#: Integration's one secret (fields ``webhookSigningKeyPrimary`` / ``...Secondary``).
BOX_PRIMARY_REF = "box-signing-primary"
BOX_SECONDARY_REF = "box-signing-secondary"

#: Triggers the connector accepts. ``FILE.*`` and ``FOLDER.*`` name an item;
#: ``WEBHOOK.DELETED`` and ``NO_ACTIVE_SESSION`` tell the worker its webhook is gone or
#: cannot deliver, so the worker repairs it.
_ITEM_TRIGGERS = {
    "FILE": (
        "UPLOADED",
        "COPIED",
        "MOVED",
        "RENAMED",
        "TRASHED",
        "DELETED",
        "RESTORED",
    ),
    "FOLDER": ("CREATED", "RENAMED", "MOVED", "TRASHED", "DELETED", "RESTORED", "COPIED"),
}
SUBSCRIBED_TRIGGERS = frozenset(
    {f"{item}.{action}" for item, actions in _ITEM_TRIGGERS.items() for action in actions}
    | {"WEBHOOK.DELETED", "NO_ACTIVE_SESSION"}
)

#: The fixed, system-assigned mapping of a Box connector endpoint.
BOX_HINT_MAPPING = EndpointMapping(
    params={
        "trigger": "trigger",
        "event_id": "id",
        "created_at": "created_at",
        "source_type": "source.type",
        "source_id": "source.id",
        "webhook_id": "webhook.id",
    }
)

#: Box ids are digit strings (``0`` is the root folder).
_BOX_ID = re.compile(r"^[0-9]{1,32}$")
#: The event id is a UUID today; the dedupe key only needs it stable and bounded.
_EVENT_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SOURCE_TYPE = re.compile(r"^[a-z_]{1,32}$")


@dataclass(frozen=True)
class BoxHint:
    trigger: str
    event_id: str
    created_at: str | None
    source_type: str | None
    source_id: str | None
    webhook_id: str | None

    def to_wire(self) -> dict[str, Any]:
        return {
            "trigger": self.trigger,
            "eventId": self.event_id,
            "createdAt": self.created_at,
            "sourceType": self.source_type,
            "sourceId": self.source_id,
            "webhookId": self.webhook_id,
        }


def _text(value: Any, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise NotificationInvalid(code)
    return value


def _well_formed(value: Any, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.match(value) else None


def build_hint(body: bytes, content_type: str) -> BoxHint:
    """Map and validate one delivery body.

    Raises:
        NotificationInvalid: with the code of the first rule that fails.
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
        mapped = apply_mapping(BOX_HINT_MAPPING, body, content_type).params
    except MappingError as exc:
        # ``body_not_json`` / ``mapping_failed`` (a body that is not an object, e.g. a list).
        raise NotificationInvalid(exc.code) from None

    trigger = mapped.get("trigger")
    if not isinstance(trigger, str) or trigger not in SUBSCRIBED_TRIGGERS:
        raise NotificationInvalid("trigger_not_subscribed")

    event_id = _text(mapped.get("event_id"), "id_invalid")
    if event_id is None or not _EVENT_ID.match(event_id):
        raise NotificationInvalid("id_invalid")

    created_at = _text(mapped.get("created_at"), "timestamp_invalid")
    if created_at is not None and not _valid_timestamp(created_at):
        raise NotificationInvalid("timestamp_invalid")

    webhook_id = _text(mapped.get("webhook_id"), "id_invalid")
    if webhook_id is not None and not _BOX_ID.match(webhook_id):
        raise NotificationInvalid("id_invalid")

    source_type = mapped.get("source_type")
    source_id = mapped.get("source_id")
    if trigger.startswith(("FILE.", "FOLDER.")):
        if (
            source_type != trigger.split(".", 1)[0].lower()
            or not isinstance(source_id, str)
            or not _BOX_ID.match(source_id)
        ):
            raise NotificationInvalid("subject_invalid")
    else:
        # No file or folder behind the trigger: keep a well-formed source, drop the rest.
        source_type = _well_formed(source_type, _SOURCE_TYPE)
        source_id = _well_formed(source_id, _BOX_ID)

    return BoxHint(
        trigger=trigger,
        event_id=event_id,
        created_at=created_at,
        source_type=source_type,
        source_id=source_id,
        webhook_id=webhook_id,
    )


def build_message(
    *, endpoint: Endpoint, delivery_id: str, received: datetime, hint: BoxHint
) -> dict[str, Any]:
    """The ``box.notification`` message (``contracts/webhooks/box-notification``).

    Tenant and connector come from the endpoint record only.
    """
    return {
        "v": 1,
        "kind": BOX_KIND,
        "deliveryId": delivery_id,
        "endpointId": endpoint.endpoint_id,
        "tenantId": endpoint.tenant_id,
        "connectorId": endpoint.target.connector_id,
        "receivedAt": received_at_wire(received),
        "hint": hint.to_wire(),
    }


def deduplication_id(*, endpoint_id: str, hint: BoxHint, body: bytes, received: datetime) -> str:
    """The FIFO ``MessageDeduplicationId``: the endpoint and Box's event id.

    Box keeps the body's ``id`` across its retries (only the delivery id header changes),
    so a retry collapses inside SQS's 5-minute window even when its bytes differ.
    """
    del body, received
    return hashlib.sha256(f"{endpoint_id}|box|{hint.event_id}".encode()).hexdigest()
