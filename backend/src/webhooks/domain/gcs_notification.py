"""Google Cloud Storage connector endpoints: a Pub/Sub push → one hint on the connector's queue.

Pure (no AWS imports). The ingress calls :func:`build_hint` after the push token is
verified, then :func:`build_message` and :func:`deduplication_id` to send it.

A hint is a reason to look at one object, never data the worker trusts: the worker
re-reads Cloud Storage. Seven fields are taken from the push body (the notification's
``message.attributes`` and ``message.messageId``), each checked for type, shape and
length, and nothing else in it (the base64 ``data``, ``subscription``, other attributes)
is read or forwarded. Every attribute is untrusted text: a signed push token proves who
sent the push, not what the object is called. The tenant, connector and queue come from
the endpoint record; a body that names another one changes nothing.

The validator must accept every notice Cloud Storage really sends: a non-2xx makes
Pub/Sub retry, then dead-letter. So only an event type outside :data:`SUBSCRIBED_EVENT_TYPES`
or a field that is malformed is refused.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec

from .connector_notification import (
    MAX_OBJECT_NAME_BYTES,
    NotificationInvalid,
    _valid_timestamp,
    group_bucket,
    has_control_character,
    received_at_wire,
)
from .mapping import MappingError, apply_mapping
from .models import Endpoint, EndpointMapping

__all__ = [
    "GCS_AUDIENCE_FIELD",
    "GCS_HINT_MAPPING",
    "GCS_ISSUER",
    "GCS_JWKS_URL",
    "GCS_KIND",
    "GCS_SENDER_FIELD",
    "SUBSCRIBED_EVENT_TYPES",
    "GcsHint",
    "build_hint",
    "build_message",
    "deduplication_id",
    "group_key",
    "policy",
]

GCS_KIND = "gcs.notification"

#: Who signs a Pub/Sub push token, and where its public keys are.
GCS_ISSUER = "https://accounts.google.com"
GCS_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"  # lambda-security: not-a-secret

#: The profile context fields the policy is built from.
GCS_AUDIENCE_FIELD = "audience"
GCS_SENDER_FIELD = "sender"

#: Cloud Storage's notification event types. ``OBJECT_METADATA_UPDATE`` is accepted and
#: ignored by the worker (so Pub/Sub does not retry it).
SUBSCRIBED_EVENT_TYPES = frozenset(
    {"OBJECT_FINALIZE", "OBJECT_DELETE", "OBJECT_ARCHIVE", "OBJECT_METADATA_UPDATE"}
)

#: The fixed, system-assigned mapping of a Google connector endpoint.
GCS_HINT_MAPPING = EndpointMapping(
    params={
        "event_type": "message.attributes.eventType",
        "bucket": "message.attributes.bucketId",
        "name": "message.attributes.objectId",
        "generation": "message.attributes.objectGeneration",
        "overwritten_by": "message.attributes.overwrittenByGeneration",
        "event_time": "message.attributes.eventTime",
        "message_id": "message.messageId",
    }
)

#: A bucket name: 3 to 222 characters of lowercase letters, digits, ``-``, ``_`` and ``.``.
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")
#: A generation is a 64-bit integer as text.
_GENERATION = re.compile(r"^[0-9]{1,20}$")
#: Pub/Sub's message id is a decimal string today; only stable and bounded matters here.
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def policy(ip_allowlist: list[str] | None, context: Mapping[str, str]) -> AuthPolicy:
    """One ``jwt`` verifier: Google's signed push token for this endpoint and sender.

    An endpoint without its audience or sender gets a policy no request can satisfy
    (a secret ref the record never has), and the ingress refuses it before that.
    """
    del ip_allowlist  # refused before the recipe runs: Google's source addresses are not fixed
    audience = context.get(GCS_AUDIENCE_FIELD)
    sender = context.get(GCS_SENDER_FIELD)
    if not audience or not sender:
        return AuthPolicy(
            verifiers=[VerifierSpec(type="bearer", config={"secretRef": "context-missing"})]
        )
    return AuthPolicy(
        verifiers=[
            VerifierSpec(
                type="jwt",
                config={
                    "issuer": GCS_ISSUER,
                    "jwksUrl": GCS_JWKS_URL,
                    "algorithms": ["RS256"],
                    "audience": audience,
                    "requiredClaims": {"email": sender, "email_verified": True},
                },
            )
        ]
    )


@dataclass(frozen=True)
class GcsHint:
    event_type: str
    bucket: str
    name: str
    generation: str
    overwritten_by_generation: str | None
    event_time: str | None
    message_id: str

    def to_wire(self) -> dict[str, Any]:
        return {
            "eventType": self.event_type,
            "bucket": self.bucket,
            "name": self.name,
            "generation": self.generation,
            "overwrittenByGeneration": self.overwritten_by_generation,
            "eventTime": self.event_time,
            "messageId": self.message_id,
        }


def _text(value: Any, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise NotificationInvalid(code)
    return value


def build_hint(body: bytes, content_type: str) -> GcsHint:
    """Map and validate one push body.

    Raises:
        NotificationInvalid: with the code of the first rule that fails.
    """
    if "json" not in (content_type or "").lower():
        raise NotificationInvalid("body_not_json")
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise NotificationInvalid("body_not_json") from None
    if not isinstance(document, dict) or not isinstance(document.get("message"), dict):
        raise NotificationInvalid("body_not_json")
    attributes = document["message"].get("attributes")
    if attributes is not None and not isinstance(attributes, dict):
        raise NotificationInvalid("body_not_json")
    try:
        mapped = apply_mapping(GCS_HINT_MAPPING, body, content_type).params
    except MappingError as exc:
        raise NotificationInvalid(exc.code) from None

    event_type = mapped.get("event_type")
    if not isinstance(event_type, str) or event_type not in SUBSCRIBED_EVENT_TYPES:
        raise NotificationInvalid("event_type_not_subscribed")

    bucket = mapped.get("bucket")
    if not isinstance(bucket, str) or not _BUCKET.match(bucket):
        raise NotificationInvalid("bucket_invalid")

    name = mapped.get("name")
    if (
        not isinstance(name, str)
        or not name
        or has_control_character(name)
        or len(name.encode("utf-8")) > MAX_OBJECT_NAME_BYTES
    ):
        raise NotificationInvalid("object_invalid")

    generation = mapped.get("generation")
    if not isinstance(generation, str) or not _GENERATION.match(generation):
        raise NotificationInvalid("generation_invalid")
    overwritten_by = _text(mapped.get("overwritten_by"), "generation_invalid")
    if overwritten_by is not None and not _GENERATION.match(overwritten_by):
        raise NotificationInvalid("generation_invalid")

    event_time = _text(mapped.get("event_time"), "timestamp_invalid")
    if event_time is not None and not _valid_timestamp(event_time):
        raise NotificationInvalid("timestamp_invalid")

    message_id = mapped.get("message_id")
    if not isinstance(message_id, str) or not _MESSAGE_ID.match(message_id):
        raise NotificationInvalid("id_invalid")

    return GcsHint(
        event_type=event_type,
        bucket=bucket,
        name=name,
        generation=generation,
        overwritten_by_generation=overwritten_by,
        event_time=event_time,
        message_id=message_id,
    )


def build_message(
    *, endpoint: Endpoint, delivery_id: str, received: datetime, hint: GcsHint
) -> dict[str, Any]:
    """The ``gcs.notification`` message (``contracts/webhooks/gcs-notification``).

    Tenant and connector come from the endpoint record only.
    """
    return {
        "v": 1,
        "kind": GCS_KIND,
        "deliveryId": delivery_id,
        "endpointId": endpoint.endpoint_id,
        "tenantId": endpoint.tenant_id,
        "connectorId": endpoint.target.connector_id,
        "receivedAt": received_at_wire(received),
        "hint": hint.to_wire(),
    }


def deduplication_id(*, endpoint_id: str, hint: GcsHint, body: bytes, received: datetime) -> str:
    """The FIFO ``MessageDeduplicationId``: the endpoint and Pub/Sub's message id.

    Pub/Sub redelivers a message with the same id, so a retry collapses inside SQS's
    5-minute window even when its bytes differ.
    """
    del body, received
    return hashlib.sha256(f"{endpoint_id}|gcs|{hint.message_id}".encode()).hexdigest()


def group_key(hint: GcsHint) -> str:
    """``0`` to ``63``: one object's notices stay in order, different objects run apart."""
    return group_bucket(hint.name)
