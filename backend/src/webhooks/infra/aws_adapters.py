"""AWS adapters: Secrets Manager reader, S3 body store, EventBridge publisher, SQS sender."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from shared_utilities.sqs_send import send_message
from shared_utilities.webhooks.verifiers import SecretMaterial

try:  # package import (tests) vs Lambda-flat (domain layer at runtime)
    from webhooks.domain.events import EVENT_SOURCE, WEBHOOK_RECEIVED
    from webhooks.domain.models import BodyRef, EndpointSecret
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.events import EVENT_SOURCE, WEBHOOK_RECEIVED
    from domain.models import BodyRef, EndpointSecret

__all__ = [
    "EnqueueError",
    "EventBridgePublisher",
    "PublishError",
    "S3BodyStore",
    "SecretsManagerReader",
    "SqsQueueSender",
]

SECRET_CACHE_SECONDS = 60
#: The field each Integration auth method stores its secret under.
_VALUE_FIELDS = ("value", "apiKey", "token", "secret")


def _secret_value(secret_string: str, field: str | None = None) -> str:
    """One value of an Integration's secret: ``field`` when named, else the usual fields.

    A named field is read from a JSON object only; anything else, or an absent or empty
    field, is ``""`` (no secret), so the verifier that needs it fails closed.
    """
    try:
        document = json.loads(secret_string)
    except ValueError:
        return "" if field else secret_string
    if field:
        value = document.get(field) if isinstance(document, dict) else None
        return value if isinstance(value, str) else ""
    if isinstance(document, dict):
        for name in _VALUE_FIELDS:
            value = document.get(name)
            if isinstance(value, str) and value:
                return value
        return ""
    return secret_string if isinstance(document, str) else ""


@dataclass(frozen=True)
class _GraceEntry:
    expires: float
    current: str
    previous: str | None
    previous_valid_until: int | None


def _grace_document(secret_string: str) -> tuple[str, int | None]:
    """``(value, previousValidUntil)`` of a ``grace_in_secret`` document."""
    try:
        document = json.loads(secret_string)
    except ValueError:
        return "", None
    if not isinstance(document, dict):
        return "", None
    value = document.get("value")
    until = document.get("previousValidUntil")
    valid_until = until if isinstance(until, int) and not isinstance(until, bool) else None
    return (value if isinstance(value, str) else ""), valid_until


class SecretsManagerReader:
    """Reads an Integration's secret by ARN; ``AWSPREVIOUS`` only inside the grace window.

    The Integration Service rotates by writing a new ``AWSCURRENT`` version of the same
    secret, so the previous value is the ``AWSPREVIOUS`` stage. Values are cached for
    ``SECRET_CACHE_SECONDS``; a rotation is therefore visible within that window, and the
    grace window must be longer than it (the management API enforces ≥ 5 minutes).

    A ``grace_in_secret`` secret (connector endpoints) carries its own grace: the
    ``AWSCURRENT`` document is ``{"value", "previousValidUntil"}``. It is cached as ONE
    entry per ARN, and a refresh reads ``AWSCURRENT`` and then, only while its grace is
    unexpired, ``AWSPREVIOUS`` — so an instance never holds a new key without the old
    key's grace.
    """

    def __init__(
        self, client: Any | None = None, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._client = client
        self._clock = clock
        self._cache: dict[tuple[str, str, str | None], tuple[float, str]] = {}
        self._grace: dict[str, _GraceEntry] = {}

    def _sm(self) -> Any:
        if self._client is None:
            self._client = boto3.client("secretsmanager")
        return self._client

    def _fetch(self, arn: str, stage: str) -> str:
        """The stage's ``SecretString``; ``""`` when the secret or stage is absent.

        Any other error (``AccessDeniedException`` included) re-raises: the handler
        answers ``500``, so nothing is accepted on a secret that could not be read.
        """
        try:
            response = self._sm().get_secret_value(SecretId=arn, VersionStage=stage)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in (
                "ResourceNotFoundException",
                "InvalidRequestException",
            ):
                raise
            return ""
        return response.get("SecretString") or ""

    def _read(self, arn: str, stage: str, field: str | None = None) -> str:
        cached = self._cache.get((arn, stage, field))
        if cached and cached[0] > self._clock():
            return cached[1]
        value = _secret_value(self._fetch(arn, stage), field)
        self._cache[(arn, stage, field)] = (self._clock() + SECRET_CACHE_SECONDS, value)
        return value

    def _grace_material(self, secret: EndpointSecret, now: int) -> SecretMaterial:
        entry = self._grace.get(secret.secret_arn)
        if entry is None or entry.expires <= self._clock():
            current, valid_until = _grace_document(self._fetch(secret.secret_arn, "AWSCURRENT"))
            previous = None
            if current and valid_until is not None and now < valid_until:
                previous, _ = _grace_document(self._fetch(secret.secret_arn, "AWSPREVIOUS"))
            entry = _GraceEntry(
                expires=self._clock() + SECRET_CACHE_SECONDS,
                current=current,
                previous=previous or None,
                previous_valid_until=valid_until,
            )
            self._grace[secret.secret_arn] = entry
        if not entry.current:
            raise KeyError(secret.ref)
        return SecretMaterial(
            current=entry.current,
            previous=entry.previous,
            previous_valid_until=entry.previous_valid_until,
        )

    def material(self, secret: EndpointSecret, now: int) -> SecretMaterial:
        if secret.grace_in_secret:
            return self._grace_material(secret, now)
        current = self._read(secret.secret_arn, "AWSCURRENT", secret.field)
        previous = None
        if secret.previous_valid_until and now < secret.previous_valid_until:
            previous = self._read(secret.secret_arn, "AWSPREVIOUS", secret.field) or None
        if not current:
            raise KeyError(secret.ref)
        return SecretMaterial(
            current=current, previous=previous, previous_valid_until=secret.previous_valid_until
        )


class S3BodyStore:
    """Claim-check for raw request bodies, under ``webhooks/`` in the runtime-data bucket.

    The bucket default key is the platform key, which the ingress role cannot use, so every
    put names the webhooks body key. A store built without one can read but not write.
    """

    def __init__(self, bucket: str, client: Any | None = None, kms_key_id: str = "") -> None:
        self._bucket = bucket
        self._client = client
        self._kms_key_id = kms_key_id

    def put(
        self,
        *,
        tenant_id: str,
        endpoint_id: str,
        delivery_id: str,
        body: bytes,
        content_type: str,
        received: datetime,
    ) -> BodyRef:
        if not self._kms_key_id:
            raise RuntimeError("WEBHOOKS_BODY_KMS_KEY_ARN is not set: refusing an unkeyed body put")
        if self._client is None:
            self._client = boto3.client("s3")
        key = f"webhooks/{tenant_id}/{endpoint_id}/{received:%Y/%m/%d}/{delivery_id}"
        digest = hashlib.sha256(body).hexdigest()
        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=body,
            ContentType=content_type[:255],
            ServerSideEncryption="aws:kms",
            SSEKMSKeyId=self._kms_key_id,
            # A label for operators. Expiry is by prefix (``webhooks/``), not by tag.
            Tagging=f"tenant_id={tenant_id}",
            Metadata={"sha256": digest, "endpoint-id": endpoint_id},
        )
        return BodyRef(
            bucket=self._bucket, key=key, content_type=content_type, size=len(body), sha256=digest
        )

    def get(self, key: str) -> tuple[bytes, str]:
        """Read a stored body back (replay). Only keys under ``webhooks/`` are readable."""
        if not key.startswith("webhooks/"):
            raise KeyError(key)
        if self._client is None:
            self._client = boto3.client("s3")
        response = self._client.get_object(Bucket=self._bucket, Key=key)
        return response["Body"].read(), response.get("ContentType") or "application/octet-stream"


class PublishError(RuntimeError):
    pass


class EventBridgePublisher:
    """Publish ``WebhookReceived``, raising :class:`PublishError` when it is not accepted.

    The ingress depends on the raise: a delivery that could not be published must
    not be acknowledged to the sender. So this keeps its own client instead of the
    fire-and-forget shared publisher.

    On EventsV2 (``bus_arn`` or ``EVENT_BUS_ARN`` naming a V2 bus) the event is
    grouped by endpoint, so one endpoint's deliveries reach a FIFO subscriber in
    order. It is deduplicated on the delivery id, so a sender's HTTP retry of the
    same delivery is suppressed by the bus (``DEDUPLICATED`` is a success). An
    operator replay is a new delivery id and is never suppressed.
    """

    def __init__(
        self,
        bus_name: str,
        client: Any | None = None,
        *,
        bus_arn: str | None = None,
        v2_client: Any | None = None,
    ) -> None:
        self._bus = bus_name
        self._client = client
        arn = bus_arn if bus_arn is not None else os.environ.get("EVENT_BUS_ARN", "")
        # An injected classic client means "this classic bus" (tests, satellites).
        self._bus_arn = arn if ":event-busv2/" in arn and client is None else ""
        self._v2_client = v2_client

    def _publish_v2(self, detail: dict[str, Any]) -> None:
        if self._v2_client is None:
            self._v2_client = boto3.client("eventbridgev2")
        tenant = str(detail.get("tenant_id") or "_")
        endpoint = str(detail.get("endpoint_id") or "_")
        delivery = str(detail.get("delivery_id") or "")
        dedup = hashlib.sha256(f"{EVENT_SOURCE}|{WEBHOOK_RECEIVED}|{delivery}".encode()).hexdigest()
        system_metadata = {"EventGroupId": f"{tenant}:endpoint:{endpoint}"[:128]}
        if delivery:
            system_metadata["DeduplicationId"] = dedup
        response = self._v2_client.put_events(
            EventBusArn=self._bus_arn,
            Entries=[
                {
                    "Source": EVENT_SOURCE,
                    "DetailType": WEBHOOK_RECEIVED,
                    "Detail": json.dumps(detail, default=str),
                    "SystemMetadata": system_metadata,
                }
            ],
        )
        entry = (response.get("Entries") or [{}])[0]
        if entry.get("ErrorCode"):
            raise PublishError(entry.get("ErrorCode") or "PutEvents failed")

    def publish(self, detail: dict[str, Any]) -> None:
        if self._bus_arn:
            self._publish_v2(detail)
            return
        if self._client is None:
            self._client = boto3.client("events")
        response = self._client.put_events(
            Entries=[
                {
                    "Source": EVENT_SOURCE,
                    "DetailType": WEBHOOK_RECEIVED,
                    "Detail": json.dumps(detail, default=str),
                    "EventBusName": self._bus,
                }
            ]
        )
        if response.get("FailedEntryCount"):
            entry = (response.get("Entries") or [{}])[0]
            raise PublishError(entry.get("ErrorCode") or "PutEvents failed")


class EnqueueError(RuntimeError):
    """``SendMessage`` failed. ``code`` is the AWS error code (or the botocore class)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


#: Well inside the ingress's 10 s timeout and the store's 30 s request timeout.
_SQS_CONFIG = Config(
    connect_timeout=2, read_timeout=3, retries={"mode": "standard", "max_attempts": 2}
)


class SqsQueueSender:
    """Sends one hint to a connector's hooks FIFO queue (connector endpoints only).

    The queue URL comes from the endpoint record; the ingress role may send only to
    ``{prefix}-{env}-connector-*-hooks.fifo``. A failure raises :class:`EnqueueError`
    with the AWS error code and nothing else, so the ingress answers ``500`` and the
    store retries.
    """

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def send(
        self, *, queue_url: str, body: str, group_id: str, deduplication_id: str, tenant_id: str
    ) -> None:
        if self._client is None:
            self._client = boto3.client("sqs", config=_SQS_CONFIG)
        try:
            send_message(
                queue_url,
                body,
                tenant_id=tenant_id,
                group_id=group_id,
                deduplication_id=deduplication_id,
                client=self._client,
            )
        except ClientError as exc:
            raise EnqueueError(exc.response.get("Error", {}).get("Code") or "ClientError") from None
        except BotoCoreError as exc:
            raise EnqueueError(type(exc).__name__) from None
