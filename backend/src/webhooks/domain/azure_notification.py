"""Azure Blob connector endpoints: an Event Grid delivery → one hint on the connector's queue.

Pure (no AWS imports). The ingress calls :func:`handshake` and :func:`build_hint` after the
delivery's key is verified, then :func:`build_message` and :func:`deduplication_id`.

A hint is a reason to look at one blob, never data the worker trusts: the worker re-reads
Blob Storage. Eight fields are taken from the one event in the body, each checked for type,
shape and length, and nothing else in it (the topic, the subject, request ids, the
diagnostics block) is read or forwarded. The key proves who sent the request, not what the
blob is called, so every field is untrusted text. The tenant, connector and queue come from
the endpoint record; a body that names another one changes nothing.

The subscription asks for one event per request. A body of more than one event is refused
(``too_many_events``) rather than half-handled, because Event Grid retries a non-2xx.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from shared_utilities.webhooks.verifiers import AuthPolicy, InboundRequest, VerifierSpec

from .connector_notification import (
    NotificationInvalid,
    _valid_timestamp,
    group_bucket,
    has_control_character,
    received_at_wire,
)
from .mapping import MappingError, apply_mapping
from .models import Endpoint, EndpointMapping

__all__ = [
    "AZURE_HINT_MAPPING",
    "AZURE_KEY_HEADER",
    "AZURE_KIND",
    "AZURE_SECRET_REF",
    "SUBSCRIBED_EVENT_TYPES",
    "VALIDATION_EVENT_TYPE",
    "AzureHint",
    "build_hint",
    "build_message",
    "deduplication_id",
    "group_key",
    "handshake",
    "policy",
]

AZURE_KIND = "azure.notification"

#: The secret ref and header of the endpoint's ``bearer`` policy: the connector's own key
#: secret, pasted into the event subscription as a secret header.
AZURE_SECRET_REF = "connector-key"  # lambda-security: not-a-secret (the name of a secret ref)
AZURE_KEY_HEADER = "x-medialake-key"

#: Event Grid's subscription check, sent once when the subscription is made.
VALIDATION_EVENT_TYPE = "Microsoft.EventGrid.SubscriptionValidationEvent"

#: The storage events the subscription asks for.
SUBSCRIBED_EVENT_TYPES = frozenset(
    {"Microsoft.Storage.BlobCreated", "Microsoft.Storage.BlobDeleted"}
)

#: The fixed, system-assigned mapping of an Azure connector endpoint. The body is an array
#: of exactly one event (checked before the mapping runs).
AZURE_HINT_MAPPING = EndpointMapping(
    params={
        "event_type": "[0].eventType",
        "event_id": "[0].id",
        "event_time": "[0].eventTime",
        "url": "[0].data.url",
        "etag": "[0].data.eTag",
        "sequencer": "[0].data.sequencer",
        "blob_type": "[0].data.blobType",
        "content_length": "[0].data.contentLength",
    }
)

#: A blob address: an ``https`` URL, percent-encoded, so up to three characters per name byte.
_MAX_URL_CHARS = 4096
_MAX_ETAG_CHARS = 128
_EVENT_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SEQUENCER = re.compile(r"^[A-Za-z0-9]{1,64}$")
_BLOB_TYPE = re.compile(r"^[A-Za-z]{1,32}$")
#: Event Grid's validation code is a GUID today; only a bounded token matters here.
_VALIDATION_CODE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_MAX_CONTENT_LENGTH = 2**63 - 1


def policy(ip_allowlist: list[str] | None, context: Mapping[str, str]) -> AuthPolicy:
    """One ``bearer`` verifier on ``x-medialake-key``, no scheme, the connector's key secret."""
    del ip_allowlist  # refused before the recipe runs: Event Grid's source addresses are not fixed
    del context  # the key is the whole proof
    return AuthPolicy(
        verifiers=[
            VerifierSpec(
                type="bearer",
                config={"secretRef": AZURE_SECRET_REF, "header": AZURE_KEY_HEADER, "scheme": ""},
            )
        ]
    )


@dataclass(frozen=True)
class AzureHint:
    event_type: str
    url: str
    etag: str | None
    sequencer: str | None
    event_time: str | None
    event_id: str
    blob_type: str | None
    content_length: int | None

    def to_wire(self) -> dict[str, Any]:
        return {
            "eventType": self.event_type,
            "url": self.url,
            "eTag": self.etag,
            "sequencer": self.sequencer,
            "eventTime": self.event_time,
            "eventId": self.event_id,
            "blobType": self.blob_type,
            "contentLength": self.content_length,
        }


def _events(body: bytes) -> list[Any]:
    """The body's event array, or a stable refusal. Exactly one event is the rule."""
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise NotificationInvalid("body_not_json") from None
    if not isinstance(document, list):
        raise NotificationInvalid("body_not_json")
    if len(document) > 1:
        raise NotificationInvalid("too_many_events")
    if not document or not isinstance(document[0], dict):
        raise NotificationInvalid("event_invalid")
    return document


def handshake(request: InboundRequest) -> tuple[int, dict[str, Any]] | None:
    """Answer Event Grid's subscription check, or ``None`` for any other delivery.

    The ingress calls this only after the key was verified, so a wrong key gets 401 even
    for a validation event. A validation event with no usable code is refused, not queued.
    """
    try:
        events = _events(request.body)
    except NotificationInvalid:
        return None  # not a handshake; ``build_hint`` gives the real refusal
    event = events[0]
    if event.get("eventType") != VALIDATION_EVENT_TYPE:
        return None
    data = event.get("data")
    code = data.get("validationCode") if isinstance(data, dict) else None
    if not isinstance(code, str) or not _VALIDATION_CODE.match(code):
        raise NotificationInvalid("validation_code_invalid")
    return 200, {"validationResponse": code}


def _text(value: Any, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise NotificationInvalid(code)
    return value


def build_hint(body: bytes, content_type: str) -> AzureHint:
    """Map and validate one delivery body.

    Raises:
        NotificationInvalid: with the code of the first rule that fails.
    """
    if "json" not in (content_type or "").lower():
        raise NotificationInvalid("body_not_json")
    _events(body)
    try:
        mapped = apply_mapping(AZURE_HINT_MAPPING, body, content_type).params
    except MappingError as exc:
        raise NotificationInvalid(exc.code) from None

    event_type = mapped.get("event_type")
    if not isinstance(event_type, str) or event_type not in SUBSCRIBED_EVENT_TYPES:
        raise NotificationInvalid("event_type_not_subscribed")

    event_id = mapped.get("event_id")
    if not isinstance(event_id, str) or not _EVENT_ID.match(event_id):
        raise NotificationInvalid("id_invalid")

    url = mapped.get("url")
    if (
        not isinstance(url, str)
        or not url.startswith("https://")
        or len(url) > _MAX_URL_CHARS
        or has_control_character(url)
    ):
        # A space is allowed: Event Grid sends the blob's address as it is, not
        # percent-encoded (a real delivery for "name with spaces.png" carried the space).
        raise NotificationInvalid("url_invalid")

    etag = _text(mapped.get("etag"), "etag_invalid")
    if etag is not None and (len(etag) > _MAX_ETAG_CHARS or has_control_character(etag)):
        raise NotificationInvalid("etag_invalid")

    sequencer = _text(mapped.get("sequencer"), "sequencer_invalid")
    if sequencer is not None and not _SEQUENCER.match(sequencer):
        raise NotificationInvalid("sequencer_invalid")

    event_time = _text(mapped.get("event_time"), "timestamp_invalid")
    if event_time is not None and not _valid_timestamp(event_time):
        raise NotificationInvalid("timestamp_invalid")

    blob_type = _text(mapped.get("blob_type"), "blob_type_invalid")
    if blob_type is not None and not _BLOB_TYPE.match(blob_type):
        raise NotificationInvalid("blob_type_invalid")

    content_length = mapped.get("content_length")
    if content_length is not None and (
        isinstance(content_length, bool)
        or not isinstance(content_length, int)
        or not 0 <= content_length <= _MAX_CONTENT_LENGTH
    ):
        raise NotificationInvalid("content_length_invalid")

    return AzureHint(
        event_type=event_type,
        url=url,
        etag=etag,
        sequencer=sequencer,
        event_time=event_time,
        event_id=event_id,
        blob_type=blob_type,
        content_length=content_length,
    )


def build_message(
    *, endpoint: Endpoint, delivery_id: str, received: datetime, hint: AzureHint
) -> dict[str, Any]:
    """The ``azure.notification`` message (``contracts/webhooks/azure-notification``).

    Tenant and connector come from the endpoint record only.
    """
    return {
        "v": 1,
        "kind": AZURE_KIND,
        "deliveryId": delivery_id,
        "endpointId": endpoint.endpoint_id,
        "tenantId": endpoint.tenant_id,
        "connectorId": endpoint.target.connector_id,
        "receivedAt": received_at_wire(received),
        "hint": hint.to_wire(),
    }


def deduplication_id(*, endpoint_id: str, hint: AzureHint, body: bytes, received: datetime) -> str:
    """The FIFO ``MessageDeduplicationId``: the endpoint and Event Grid's event id.

    Event Grid keeps the event id across its retries, so a retry collapses inside SQS's
    5-minute window.
    """
    del body, received
    return hashlib.sha256(f"{endpoint_id}|azure|{hint.event_id}".encode()).hexdigest()


def group_key(hint: AzureHint) -> str:
    """``0`` to ``63``: one blob's events stay in order, different blobs run apart."""
    return group_bucket(hint.url)
