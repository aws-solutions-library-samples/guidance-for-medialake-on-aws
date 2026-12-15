"""S3 Connector Lambda Handler 4.3.0.

Processes S3 events via SQS with:
- Object classification engine
- Key filtering (include / exclude pattern lists)
- Full S3 event type handling
- Checksum acquisition (S3-native CRC64NVME only)
- Deduplication enforcement
- Asset Service integration
- Partial batch failure reporting
- Enhanced metadata: file size and last-modified from S3 HEAD (since 1.1.0)

Settings: the connector's declared settings arrive as ``CONNECTOR_CONFIG`` —
the JSON the connectors service validated against this version's template, set at
provisioning and pushed again on every change. This worker reads ``prefixFilter`` and
``dedupStrategy`` from it; everything else in it shapes provisioning, not ingestion.

Object version: EventBridge names the object's version ``version-id`` and its ETag
``etag`` in ``detail.object``; :class:`S3Object` reads both those spellings and the
notification-style ``versionId`` / ``eTag``.

Provider-agnostic location contract (3.0.0): the asset-register POST body and all
published events use ``storage_location`` / ``storageLocation`` (``{provider, uri,
locator}``) instead of the S3-shaped ``s3_location`` / ``s3Location``; by-location
lookup is keyed on the canonical ``storage_uri`` (``s3://bucket/key``). The dormant
storage-service quota hook is removed.

Event flow: S3 bucket → EventBridge → SQS queue → this Lambda

"""

import contextlib
import contextvars
import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import breaker
import failure_store
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from caller_proof import add_caller_proof
from classifier import classify_object
from four_axis import to_classification
from identity_proof import IDENTITY_PROOF_HEADER, audience_for_url, mint_identity_proof
from prefix_filter import matches_prefix_filter
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

logger = Logger()
tracer = Tracer()
metrics = Metrics()
processor = BatchProcessor(event_type=EventType.SQS)


CONNECTOR_ID = os.environ.get("CONNECTOR_ID", "")
TENANT_ID = os.environ.get("TENANT_ID", "")
DEPLOYED_VERSION = os.environ.get("DEPLOYED_VERSION", "1.0.0")
#: EventsV2 put_events attempts per batch, and the error codes worth retrying.
_PUBLISH_ATTEMPTS = 6
_RETRYABLE_PUBLISH_CODES = frozenset({"Throttling", "ThrottlingException", "InternalFailure"})

#: Registration decisions that introduce NEW processable content into the
#: catalog — the only outcomes for which ``ObjectIngested`` is published
#: (each carries the minted/affected assetId). Everything else (no_op,
#: duplicate_review quarantine, duplicate_prevented, duplicate_merged,
#: storage_class_reconciled, reconciled / derived_representation pipeline
#: artifacts) is either nothing-new or pipeline-produced: publishing for
#: those fans out one guaranteed-failure or duplicate pipeline execution
#: per matching trigger.
INGESTED_DECISIONS = frozenset(
    {
        "new_asset",
        "independent",
        "duplicate_linked",
        "new_version",
        # An object linked as the next version of an asset is new content of THAT
        # asset: pipelines run on it as on any
        # new version.
        "version_of",
        "link_as_version",
        # The completion of a multipart upload whose asset was registered from its
        # first part. The part-time registration started no pipelines (the
        # object did not exist), so this is the first moment the content can be
        # processed and the moment ObjectIngested announces it.
        "upload_finalized",
    }
)

#: Bytes of an in-progress upload's first part read for classification.
#: The same 10 MB the object path downloads whole for ffprobe accuracy, so a part
#: of up to 10 MB is classified from all of its bytes.
PART_PROBE_BYTES = 10 * 1024 * 1024

# Connector-scoped metric identity. Every metric this Worker emits carries its
# deploy-time connector + tenant as default dimensions (under the MediaLake/Connectors
# namespace set via POWERTOOLS_METRICS_NAMESPACE by the provisioner), so metrics are
# structurally addressable per connector rather than swept from an unscoped account-wide
# search. Guarded on non-empty so local/test invocations (no env) keep the bare namespace
# and CloudWatch never sees an empty dimension value.
if CONNECTOR_ID and TENANT_ID:
    metrics.set_default_dimensions(ConnectorId=CONNECTOR_ID, TenantId=TENANT_ID)
ASSET_SERVICE_URL = os.environ.get("ASSET_SERVICE_URL", "")
EVENT_BUS_NAME = os.environ["EVENT_BUS_NAME"]

# Client timeout (seconds) for synchronous Asset Service calls. This MUST be larger
# than API Gateway's integration timeout (hard max 29s) so the connector waits for and
# observes the REAL response (2xx / 4xx / 5xx) instead of tripping its own read timeout
# first and misreporting a slow-but-alive Asset Service as "unavailable". The ingest
# Lambda's own function timeout is 300s and the SQS visibility timeout is 6x that, so a
# 30s default leaves ample headroom. Override via the ASSET_SERVICE_TIMEOUT env var.
ASSET_SERVICE_TIMEOUT = int(os.environ.get("ASSET_SERVICE_TIMEOUT", "30"))


def _load_connector_config() -> dict[str, Any] | None:
    """The connector's validated settings, or None when ``CONNECTOR_CONFIG`` is unusable.

    None is not "no settings": the connectors service always sets the variable, so its
    absence is a misconfiguration and ``handler()`` refuses the batch rather than
    ingesting everything with no key filter.
    """
    raw = os.environ.get("CONNECTOR_CONFIG", "")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


CONNECTOR_CONFIG = _load_connector_config()

# The connector's effective version retention,
# computed by the Connectors API and pushed here. Sent with every registration so the
# Asset Service prunes history to it. Absent: the Asset Service's deploy default.
try:
    VERSION_RETENTION = json.loads(os.environ.get("VERSION_RETENTION", "{}")) or None
except (json.JSONDecodeError, TypeError):
    VERSION_RETENTION = None


# =============================================================================
# AWS Clients (lazy-initialized singletons)
# =============================================================================

import boto3  # noqa: E402

_s3_client = None
_events_client = None


def _get_s3_client() -> Any:
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def _get_events_client() -> Any:
    global _events_client  # noqa: PLW0603
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


#: EventsV2 bus ARN, injected by the connector provisioner where the Region runs
#: EventsV2. When set, connector events go there instead of the classic bus.
EVENT_BUS_ARN = os.environ.get("EVENT_BUS_ARN", "")
_events_v2_client = None

#: Identity of the S3 event being handled (bucket, key, version id, sequencer), set by
#: ``route_event`` for the duration of one record. ``_publish_connector_event`` derives
#: each published event's EventsV2 ``DeduplicationId`` from it, so an SQS redelivery of
#: the same S3 event publishes ``DEDUPLICATED`` instead of starting every matching
#: pipeline a second time. ``None`` when the event
#: carries neither a version id nor a sequencer: then two distinct events could look
#: alike, and no deduplication id is better than a wrong one.
_current_s3_identity: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_s3_identity", default=None
)


#: Older S3 versions of the object being handled, from a sync history import (the
#: relay's ``_history``, oldest first). Sent with the registration and applied by the
#: Asset Service only when it mints the asset.
_current_history: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "current_history", default=None
)

#: The SQS message being handled and the queue it came from, so a version the Asset
#: Service holds (``hash_pending``) can be sent back here once its checksum is known.
_current_message: contextvars.ContextVar[tuple[dict, str] | None] = contextvars.ContextVar(
    "current_message", default=None
)

#: The CRC64NVME the checksum worker computed for a held version (``_checksum`` on the
#: returned message). ``{"unavailable": True}`` when it could not compute one, so the
#: event is registered rather than held again.
_current_replay_checksum: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "current_replay_checksum", default=None
)


def _s3_event_identity(bucket: str, obj: Any) -> str | None:
    version_id = getattr(obj, "versionId", None)
    sequencer = getattr(obj, "sequencer", None)
    if not version_id and not sequencer:
        return None
    return f"{bucket}|{obj.key}|{version_id or ''}|{sequencer or ''}"


def _deduplication_id(source: str, detail_type: str, identity: str) -> str:
    """``sha256(source|detail_type|identity)``: the platform rule with the
    S3 event identity in place of an event id."""
    return hashlib.sha256(f"{source}|{detail_type}|{identity}".encode()).hexdigest()


def _put_connector_events(Entries: list[dict[str, Any]]) -> dict[str, Any]:  # noqa: N803
    """``put_events`` on EventsV2 when ``EVENT_BUS_ARN`` names a V2 bus, else classic.

    Returns the classic response shape (``FailedEntryCount``, ``Entries``) either way.
    On V2 each entry is grouped per connector, as the shared publisher groups
    ``media-lake.connectors`` events; ``DEDUPLICATED`` is not a failure.
    """
    global _events_v2_client  # noqa: PLW0603
    if ":event-busv2/" not in EVENT_BUS_ARN:
        classic = [{k: v for k, v in e.items() if not k.startswith("_")} for e in Entries]
        return _get_events_client().put_events(Entries=classic)
    if _events_v2_client is None:
        _events_v2_client = boto3.client("eventbridgev2")
    v2_entries = []
    for entry in Entries:
        try:
            detail = json.loads(entry.get("Detail") or "{}")
        except (TypeError, ValueError):
            detail = {}
        tenant = str(detail.get("tenant_id") or "_")
        group = f"{tenant}:connector:{detail.get('connector_id') or CONNECTOR_ID}"[:128]
        system_metadata: dict[str, str] = {"EventGroupId": group}
        if entry.get("_dedup_identity"):
            system_metadata["DeduplicationId"] = _deduplication_id(
                entry["Source"], entry["DetailType"], entry["_dedup_identity"]
            )
        v2_entries.append(
            {
                "Source": entry["Source"],
                "DetailType": entry["DetailType"],
                "Detail": entry.get("Detail") or "{}",
                "SystemMetadata": system_metadata,
            }
        )
    # A burst (a full sync) gets entries refused with Throttling. Those are
    # retried with backoff, only the refused ones, so an ingested object still
    # starts its pipeline.
    results: list[dict[str, Any]] = [{} for _ in v2_entries]
    pending = list(range(len(v2_entries)))
    for attempt in range(_PUBLISH_ATTEMPTS):
        if attempt:
            time.sleep(min(2.0, 0.1 * 2**attempt) * (0.5 + random.random()))
        response = _events_v2_client.put_events(
            EventBusArn=EVENT_BUS_ARN, Entries=[v2_entries[i] for i in pending]
        )
        retry = []
        for i, r in zip(pending, response.get("Entries") or [], strict=False):
            results[i] = r
            if r.get("ErrorCode") in _RETRYABLE_PUBLISH_CODES:
                retry.append(i)
        pending = retry
        if not pending:
            break
    failed = [r for r in results if r.get("ErrorCode") and r.get("ErrorCode") != "DEDUPLICATED"]
    return {"FailedEntryCount": len(failed), "Entries": results}


_sqs_client = None
# Set (same-account only) by the provisioner; empty → the async compute path is disabled.
CHECKSUM_COMPUTE_QUEUE_URL = os.environ.get("CHECKSUM_COMPUTE_QUEUE_URL", "")


def _get_sqs_client() -> Any:
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


def _checksum_compute_message(
    bucket: str, key: str, storage_location: dict, version_id: str | None
) -> dict[str, Any]:
    return {
        "bucket": bucket,
        "key": key,
        # The worker hashes THIS version, not whatever is current when it
        # runs.
        "versionId": version_id,
        "storageLocation": storage_location,
        "connectorId": CONNECTOR_ID,
        "tenantId": TENANT_ID,
        "region": os.environ.get("AWS_REGION", "us-east-1"),
    }


def _enqueue_checksum_compute(
    bucket: str,
    key: str,
    storage_location: dict,
    version_id: str | None = None,
    history_of: str | None = None,
) -> None:
    """Best-effort, non-blocking: enqueue an async CRC64NVME compute when the native digest
    is absent. Failures never block registration — the object stays hashless.
    ``history_of`` names the asset whose non-current version row the hash attaches to.
    """
    if not CHECKSUM_COMPUTE_QUEUE_URL:
        return
    message = _checksum_compute_message(bucket, key, storage_location, version_id)
    if history_of:
        message["historyOf"] = history_of
    try:
        _get_sqs_client().send_message(
            QueueUrl=CHECKSUM_COMPUTE_QUEUE_URL, MessageBody=json.dumps(message)
        )
    except Exception as e:  # noqa: BLE001 — best-effort; never block ingestion
        logger.warning(
            "Failed to enqueue async checksum compute",
            extra={"error": str(e), "key": key},
        )


def _can_hold_for_checksum() -> bool:
    """Whether a hashless version may wait for its checksum.

    When it may not, the registration says ``checksumUnavailable`` and the Asset
    Service decides without the hash rather than answering ``hash_pending``.

    Needs the compute queue, the message being handled and its queue to come back to,
    and no earlier attempt: an event that has been back once is never held again.
    """
    return bool(
        CHECKSUM_COMPUTE_QUEUE_URL
        and _current_message.get() is not None
        and _current_replay_checksum.get() is None
    )


def _hold_for_checksum(
    bucket: str, key: str, storage_location: dict, version_id: str | None, registered: dict
) -> None:
    """Queue the checksum of a held version, with the event to return once it is known.

    Not best-effort: the Asset Service wrote nothing for a ``hash_pending`` version, so
    a lost request would lose the version. A failure raises and the event redrives.
    """
    message = _current_message.get()
    if message is None:
        raise AssetServiceIngestError("hash_pending without a message to return")
    body, queue_url = message
    request = _checksum_compute_message(bucket, key, storage_location, version_id)
    request["replay"] = {
        "queueUrl": queue_url,
        "body": body,
        "priorObjectVersionId": registered.get("priorObjectVersionId"),
        "priorHashed": bool(registered.get("priorHashed", True)),
    }
    try:
        _get_sqs_client().send_message(
            QueueUrl=CHECKSUM_COMPUTE_QUEUE_URL, MessageBody=json.dumps(request)
        )
    except Exception as e:
        raise AssetServiceIngestError(f"Could not queue the checksum of a held version: {e}") from e
    metrics.add_metric(name="VersionsHeldForChecksum", unit=MetricUnit.Count, value=1)
    logger.info(
        "Version held until its checksum is computed",
        extra={"key": key, "version_id": version_id},
    )


# =============================================================================
# Asset Service Client
# =============================================================================


class AssetServiceIngestError(Exception):
    """Raised when registering an object with the Asset Service fails.

    This propagates out of ``record_handler`` so the Powertools ``BatchProcessor``
    marks the SQS record as a partial-batch failure. SQS then redrives the message
    (and lands it in the DLQ after ``maxReceiveCount``) instead of the connector
    silently deleting it. Previously an ingest timeout/error returned ``None`` and
    the record was acknowledged as success — permanently dropping the object from
    the catalog with no retry.
    """


class RootNotAcceptingError(Exception):
    """The asset service refused a new object because the connector's storage root does
    not accept intake right now (``409 ROOT_NOT_ACCEPTING``): the connector is paused,
    mid-transition or not projected yet.

    Not a processing failure. :func:`handler` keeps the message on the queue with a
    backoff, and re-sends it near the redrive limit so it never reaches the DLQ.
    """


#: Asset-service refusal codes for intake through the connector's storage root.
ROOT_NOT_ACCEPTING = "ROOT_NOT_ACCEPTING"
ROOT_DELETED = "ROOT_DELETED"

#: Backoff for a deferred message: 30 s doubling per receive, at most SQS's 15 minutes.
_DEFER_BASE_SECONDS = 30
_DEFER_MAX_SECONDS = 900
#: The connector queue's retention (``MessageRetentionPeriod``, 14 days). A deferred copy
#: older than this would have expired anyway; it is dropped with a metric.
_RETENTION_SECONDS = 14 * 24 * 3600
#: The redrive limit when the queue's own policy cannot be read.
_DEFAULT_MAX_RECEIVE = 3
#: Body field carrying the first receipt time (epoch ms) across re-sent copies.
FIRST_RECEIVED_FIELD = "_first_received_at"
_max_receive_cache: dict[str, int] = {}


def _queue_url_for_arn(arn: str) -> str:
    """``arn:aws:sqs:{region}:{account}:{name}`` -> the queue URL."""
    parts = (arn or "").split(":")
    if len(parts) != 6 or parts[2] != "sqs":
        return ""
    region, account, name = parts[3], parts[4], parts[5]
    return f"https://sqs.{region}.amazonaws.com/{account}/{name}"


def _max_receive_count(queue_url: str) -> int:
    """The queue's redrive ``maxReceiveCount``, read once per container."""
    if queue_url not in _max_receive_cache:
        limit = _DEFAULT_MAX_RECEIVE
        try:
            attrs = _get_sqs_client().get_queue_attributes(
                QueueUrl=queue_url, AttributeNames=["RedrivePolicy"]
            )["Attributes"]
            limit = int(
                json.loads(attrs.get("RedrivePolicy") or "{}").get("maxReceiveCount") or limit
            )
        except Exception as exc:  # noqa: BLE001 - the default is the provisioned value
            logger.warning("Could not read the queue's redrive policy", extra={"error": str(exc)})
        _max_receive_cache[queue_url] = limit
    return _max_receive_cache[queue_url]


def _defer_seconds(receive_count: int) -> int:
    """Backoff for the ``receive_count``-th refusal, with jitter, capped at 15 minutes."""
    base = min(_DEFER_MAX_SECONDS, _DEFER_BASE_SECONDS * 2 ** max(0, receive_count - 1))
    return min(_DEFER_MAX_SECONDS, base + random.randint(0, max(1, base // 4)))  # noqa: S311


def _defer_root_not_accepting(record: SQSRecord) -> bool:
    """Keep a refused message for later. Returns True when the original must be acked.

    Below the redrive limit the message's visibility is pushed out by the backoff and the
    record fails, so SQS hands it back later. At the last receive before the limit an
    identical copy, carrying the original first-receipt time, is sent with a delay and
    the original is acknowledged, so the DLQ only ever receives real failures. A copy
    older than the queue's retention is dropped. Idempotent registration (by event
    identity) makes a duplicate copy harmless.
    """
    arn = getattr(record, "event_source_arn", "") or ""
    queue_url = _queue_url_for_arn(arn)
    attributes = record.raw_event.get("attributes") or {}
    receive_count = int(attributes.get("ApproximateReceiveCount") or 1)
    try:
        body = json.loads(record.body)
    except json.JSONDecodeError:
        body = {}
    first_ms = int(
        body.get(FIRST_RECEIVED_FIELD)
        or attributes.get("ApproximateFirstReceiveTimestamp")
        or int(time.time() * 1000)
    )
    if time.time() - first_ms / 1000 > _RETENTION_SECONDS:
        metrics.add_metric(name="RootNotAcceptingExpired", unit=MetricUnit.Count, value=1)
        logger.error(
            "A message waited longer than the queue's retention for its root; dropping it",
            extra={"first_received_ms": first_ms},
        )
        return True
    delay = _defer_seconds(receive_count)
    if not queue_url:
        # No queue to act on (a direct invocation): let it fail and redeliver normally.
        metrics.add_metric(name="RootNotAcceptingDeferred", unit=MetricUnit.Count, value=1)
        return False
    sqs = _get_sqs_client()
    if receive_count >= _max_receive_count(queue_url) - 1:
        body[FIRST_RECEIVED_FIELD] = first_ms
        try:
            sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(body), DelaySeconds=delay)
        except Exception as exc:  # noqa: BLE001 - fall back to an ordinary redelivery
            logger.error("Could not re-send a deferred message", extra={"error": str(exc)})
            return False
        metrics.add_metric(name="RootNotAcceptingRequeued", unit=MetricUnit.Count, value=1)
        logger.info(
            "Root not accepting; re-sent the message before the redrive limit",
            extra={"receive_count": receive_count, "delay_seconds": delay},
        )
        return True
    try:
        sqs.change_message_visibility(
            QueueUrl=queue_url, ReceiptHandle=record.receipt_handle, VisibilityTimeout=delay
        )
    except Exception as exc:  # noqa: BLE001 - the queue's own visibility timeout applies
        logger.warning(
            "Could not extend a deferred message's visibility", extra={"error": str(exc)}
        )
    metrics.add_metric(name="RootNotAcceptingDeferred", unit=MetricUnit.Count, value=1)
    logger.info(
        "Root not accepting; deferred the message",
        extra={"receive_count": receive_count, "delay_seconds": delay},
    )
    return False


def _idempotency_key(method: str, path: str, body: dict) -> str:
    """Deterministic idempotency key for a write.

    Keyed on the OPERATION identity, not the exact payload — so the same object version /
    same per-Location change always yields the same key across redeliveries and replays
    (a new object version has a different ``eTag`` → a different key → a real new_version):
    - POST /assets → method + path + canonical ``storageLocation.uri`` + ``eTag``
    - PATCH        → method + path + ``change`` discriminator
    - A part-time registration adds the ``uploadId`` and ``uploadStatus``: it
      carries no eTag, and it must never share a key with the completion registration
      of the same uri (that one is the real ingest and has to reach the server).
    """
    loc = body.get("storageLocation") or {}
    parts = [
        method,
        path,
        str(loc.get("uri", "")),
        str(body.get("eTag", "") or ""),
        str(body.get("change", "") or ""),
    ]
    # Two S3 versions with the same ETag (identical bytes written twice) are two
    # registrations, not a replay of one. Appended
    # only when present, so an unversioned object keeps the key it always had.
    version_id = body.get("versionId") or (loc.get("locator") or {}).get("versionId")
    if version_id:
        parts.append(str(version_id))
    if body.get("uploadStatus"):
        parts += [str(body.get("uploadId", "") or ""), str(body["uploadStatus"])]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _asset_service_request(
    method: str,
    path: str,
    body: dict | None = None,
    timeout: int = ASSET_SERVICE_TIMEOUT,
) -> tuple[int, dict]:
    """Make a signed HTTP request to the Asset Service via API Gateway.

    The request carries this Worker's signed identity (``X-ML-Identity-Proof``, a
    presigned ``sts:GetCallerIdentity`` from the vendored ``identity_proof``
    module) and a SigV4 signature. The custom authorizer verifies the proof at STS
    and binds this connector's role to its tenant's ``connector-worker``.

    Returns (status_code, response_body_dict).
    Returns (0, {}) on connection failure — callers decide whether that is
    retryable (see ``_ingest_to_asset_service``).
    """
    if not ASSET_SERVICE_URL:
        return 0, {}

    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    url = f"{ASSET_SERVICE_URL}{path}"
    data = json.dumps(body).encode() if body else b""

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-Tenant-ID": TENANT_ID,
        # Names the identity the Worker acts as. The authorizer resolves WHO is
        # calling from the identity proof below, never from this header; a
        # connector role is only ever its tenant's connector-worker.
        "X-Source-Service": "connector-worker",
    }
    # Idempotency-Key on writes: deterministic per (operation, object),
    # so an SQS redelivery — or a Human Review replay within the bounded window —
    # returns the cached result instead of re-applying. Signed with the request so
    # the Asset Service can trust it. Beyond the window the server falls back to the
    # decision rule (no_op on a known, unchanged storage_uri) + the registration
    # conditional-write guard, so even a 90-day-later replay cannot mint a duplicate.
    if method in ("POST", "PATCH", "PUT") and body:
        headers["Idempotency-Key"] = _idempotency_key(method, path, body)

    _t0 = time.perf_counter()
    try:
        # Identity proof first (inside the signature), then SigV4.
        session = BotocoreSession()
        credentials = session.get_credentials().get_frozen_credentials()
        region = os.environ.get("AWS_REGION", "us-east-1")
        headers[IDENTITY_PROOF_HEADER] = mint_identity_proof(
            audience=audience_for_url(url), credentials=credentials, region=region
        )
        aws_request = AWSRequest(method=method, url=url, data=data, headers=headers)
        signer = SigV4Auth(credentials, "execute-api", region)
        # Inside the signature: the authorizer binds connector-worker to this
        # connector's role and tenant (service-caller-proof design, section 9).
        add_caller_proof(aws_request, credentials)
        signer.add_auth(aws_request)

        # Build urllib request with signed headers
        req = urllib.request.Request(
            url,
            data=data if data else None,
            headers=dict(aws_request.headers),
            method=method,
        )
        resp = urllib.request.urlopen(req, timeout=timeout)  # noqa: S310  # nosec B310
        body_bytes = resp.read()
        resp_body = json.loads(body_bytes.decode()) if body_bytes else {}
        logger.debug(
            "Asset Service response",
            extra={
                "method": method,
                "path": path,
                "status": resp.status,
                "elapsed_ms": round((time.perf_counter() - _t0) * 1000, 1),
            },
        )
        return resp.status, resp_body
    except urllib.error.HTTPError as e:
        try:
            err_bytes = e.read()
            resp_body = json.loads(err_bytes.decode()) if err_bytes else {}
        except Exception:
            resp_body = {}
        logger.debug(
            "Asset Service returned HTTP error status",
            extra={
                "method": method,
                "path": path,
                "status": e.code,
                "elapsed_ms": round((time.perf_counter() - _t0) * 1000, 1),
            },
        )
        return e.code, resp_body
    except (urllib.error.URLError, ConnectionError, OSError) as e:
        # Connection refused / DNS / read timeout, etc. Report elapsed time and the
        # configured timeout so a "read operation timed out" is unambiguous in logs.
        logger.warning(
            "Asset Service unavailable",
            extra={
                "error": str(e),
                "method": method,
                "path": path,
                "timeout": timeout,
                "elapsed_ms": round((time.perf_counter() - _t0) * 1000, 1),
            },
        )
        return 0, {}


def _to_snake(name: str) -> str:
    """Convert a camelCase key to snake_case (``storageLocation`` -> ``storage_location``)."""
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _snake_keys(obj: Any) -> Any:
    """Recursively snake_case all dict keys in an event detail payload."""
    if isinstance(obj, dict):
        return {_to_snake(k): _snake_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_snake_keys(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Trigger envelope (trigger-output/3)
# ---------------------------------------------------------------------------
#
# Built INLINE rather than imported from the shared-utilities layer.
#
# A connector version is an independently-built artifact: CodeBuild's source asset is
# only this version directory (ConnectorBuildStack uploads
# ``extensions/connectors/<type>/<version>`` as the whole source), so a monorepo layer
# is not importable while its unit tests run. Importing one failed the build for all
# three built versions and rolled the stack back. The layer IS present at RUNTIME —
# ``SHARED_UTILITIES_LAYER_ARN`` is attached to every per-connector Lambda — which is
# exactly why the gap stayed invisible until deploy.
#
# The wire FORMAT is the contract, not this code. The canonical definition and its
# parser live in the shared-utilities layer, and drift is caught by
# ``backend/tests/pipelines/test_trigger_producer_contract.py``: it runs this
# connector's real publish path and validates what it emits with the canonical
# ``parse_envelope``, so a schema change fails that test rather than silently
# diverging here.
#
# Keys are camelCase BY CONTRACT, which is why ``_publish_connector_event``
# deliberately exempts the envelope from its recursive snake_case pass.

TRIGGER_OUTPUT_SCHEMA = "trigger-output/3"


def _build_trigger_envelope(
    *,
    origin_kind: str,
    subject_asset_ids: list[str] | None = None,
    params: dict[str, Any] | None = None,
    triggered_by: str = "",
    representation_pin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical ``trigger-output/3`` envelope.

    ``subject`` is the FIRST subject and ``subjects`` is the whole list, so a
    single-subject consumer never has to know whether it was handed a fan-out.

    A subject is a platform ``Ref``: ``{"kind": "asset", "assetId"}``
    for an object the connector ingested. The ``kind`` is what lets the trigger worker
    tell an asset from an asset segment or an entity without probing keys.
    """
    ids = [str(asset_id) for asset_id in (subject_asset_ids or []) if asset_id]
    subjects: list[dict[str, Any]] = [{"kind": "asset", "assetId": asset_id} for asset_id in ids]
    # The source representation version this event announces, beside the reference
    # (never on it: a ref is identity). The trigger worker keeps it, and node core
    # resolves exactly this version.
    if representation_pin and subjects:
        subjects[0] = {**subjects[0], "metadata": {"representation": dict(representation_pin)}}
    return {
        "schema": TRIGGER_OUTPUT_SCHEMA,
        "subject": subjects[0] if subjects else None,
        "subjects": subjects,
        "params": dict(params or {}),
        "origin": {"kind": origin_kind, "triggeredBy": triggered_by},
    }


def _publish_connector_event(event_type: str, detail: dict) -> None:
    """Publish a snake_case event to EventBridge (fire-and-forget).

    Media Lake service events use snake_case detail keys — matching every other
    domain's events and the pipeline EventBridge trigger patterns, which filter on
    ``detail.tenant_id`` / ``detail.asset_type`` (see
    ``pipelines/domain/trigger_provisioner.py``). Detail keys are recursively
    snake_cased here so individual handlers can keep their internal (camelCase)
    shapes while the published event stays convention-compliant.

    NOTE: this is the EVENT path only — the Asset Service API request bodies built
    in ``_ingest_to_asset_service`` intentionally stay camelCase (the REST contract).

    The ``envelope`` key is EXEMPT from the snake_case pass: it is the canonical
    ``trigger-output/3`` envelope, whose keys are camelCase by contract because the
    trigger worker and every other consumer read them that way.
    """
    try:
        # The trigger envelope is a VERSIONED CROSS-SERVICE CONTRACT with its own key
        # convention (camelCase: assetId, triggeredBy), so it is lifted out before the
        # recursive snake_case and put back verbatim.
        #
        # Without this, `assetId` became `asset_id`, `subject_ids()` read no subject,
        # and `parse_envelope()` REJECTED the event outright — so the trigger worker
        # refused every connector-originated start and no connector-triggered pipeline
        # could run. Both conventions are correct; they simply must not be conflated.
        envelope = detail.get("envelope")
        enriched = _snake_keys({k: v for k, v in detail.items() if k != "envelope"})
        if envelope is not None:
            enriched["envelope"] = envelope
        enriched["connector_id"] = CONNECTOR_ID
        enriched["tenant_id"] = TENANT_ID
        enriched["version"] = DEPLOYED_VERSION
        response = _put_connector_events(
            Entries=[
                {
                    "Source": "media-lake.connectors",
                    "DetailType": event_type,
                    "EventBusName": EVENT_BUS_NAME,
                    "Detail": json.dumps(enriched),
                    "_dedup_identity": _current_s3_identity.get(),
                }
            ]
        )
        # put_events returns HTTP 200 even when individual entries fail; a
        # non-zero FailedEntryCount means the event was silently dropped (the
        # pipeline trigger would never fire), so surface it instead of swallowing.
        if response.get("FailedEntryCount"):
            logger.warning(
                "Event publish reported failed entries",
                extra={"type": event_type, "entries": response.get("Entries", [])},
            )
    except Exception as e:
        logger.warning("Failed to publish event", extra={"error": str(e), "type": event_type})


# =============================================================================
# Provider-agnostic location rendering
# =============================================================================


def _storage_location(
    bucket: str,
    key: str,
    region: str | None = None,
    account_id: str | None = None,
    version_id: str | None = None,
) -> dict[str, Any]:
    """Render a storage location for an S3 object.

    Returns ``{rootId, key, provider, uri, locator}``. ``rootId`` (this connector's id)
    and ``key`` are what the asset service addresses the object by (3.6.0): the
    registration and by-location calls send only those (:func:`_register_location`).
    ``uri`` (``s3://{bucket}/{key}``) and ``locator`` stay for this connector's own
    events and Human Review records. Null locator members are omitted.
    """
    locator: dict[str, Any] = {"bucket": bucket, "key": key}
    if region:
        locator["region"] = region
    if account_id:
        locator["accountId"] = account_id
    if version_id:
        locator["versionId"] = version_id
    return {
        "rootId": CONNECTOR_ID,
        "key": key,
        "provider": "s3",
        "uri": f"s3://{bucket}/{key}",
        "locator": locator,
    }


def _register_location(location: dict[str, Any]) -> dict[str, Any]:
    """The asset service's Location for ``location``: root, key, version, storage class."""
    out: dict[str, Any] = {"rootId": location.get("rootId") or CONNECTOR_ID, "key": location["key"]}
    version_id = (location.get("locator") or {}).get("versionId")
    if version_id:
        # The provider's object version; ``versionId`` elsewhere means a catalog version.
        out["objectVersionId"] = version_id
    if location.get("storageClass"):
        out["storageClass"] = location["storageClass"]
    return out


def _version_kwargs(version_id: str | None) -> dict[str, str]:
    """``{"VersionId": ...}`` for an S3 read pinned to one object version.

    Every read on the ingest path is pinned to the version the event names. Without it
    two overwrites in quick succession registered the first event with the second
    version's size, hash and tags.
    """
    return {"VersionId": version_id} if version_id else {}


#: The S3 annotation that links an object as the next version of an asset:
#: ``{"assetId": "...", "representationId": "..."}``. Names cannot start with "aws"
#: or "s3", hence the dotted ``medialake.`` prefix.
VERSION_LINK_ANNOTATION = "medialake.version-of"
#: Annotations are unavailable in some Regions (me-central-1, me-south-1); there the
#: read fails and the object registers without a link.
_ANNOTATIONS_UNSUPPORTED = {"MethodNotAllowed", "NotImplemented", "InvalidRequest"}


def _read_version_link(bucket: str, key: str, version_id: str | None = None) -> dict | None:
    """The ``medialake.version-of`` annotation as ``{"assetId", "representationId"}``.

    The customer's link carrier: the object is the next version of the
    named representation, which must live in this connector's root. ``None`` when the
    object carries none, the payload is not a link, the client predates the annotation
    API, or the Region does not support annotations. Never raises. Object tags carry
    no version link.
    """
    client = _get_s3_client()
    getter = getattr(client, "get_object_annotation", None)
    if getter is None:
        return None
    try:
        resp = getter(
            Bucket=bucket,
            Key=key,
            AnnotationName=VERSION_LINK_ANNOTATION,
            **_version_kwargs(version_id),
        )
        body = resp.get("AnnotationPayload") or resp.get("Body")
        raw = body.read() if hasattr(body, "read") else body
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        payload = json.loads(raw or "{}")
    except Exception as e:  # noqa: BLE001 — no annotation is the normal answer
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code not in ("NoSuchAnnotation", "NoSuchKey", "404", *_ANNOTATIONS_UNSUPPORTED):
            logger.info("Version-link annotation not read", extra={"key": key, "error": str(e)})
        return None
    asset_id = str((payload or {}).get("assetId") or "").strip()
    rep_id = str((payload or {}).get("representationId") or "").strip()
    if not asset_id or not rep_id or "/" in asset_id or "/" in rep_id:
        logger.warning("Ignoring malformed version-link annotation", extra={"key": key})
        return None
    return {"assetId": asset_id, "representationId": rep_id, "carrier": "annotation"}


def _fetch_object_tags(bucket: str, key: str, version_id: str | None = None) -> dict[str, str]:
    """Fetch S3 object tags as a ``{key: value}`` dict (empty on failure).

    Surfaces producer-stamped ``medialake-*`` tags (asset-id / derived-from /
    representation-purpose) so the four-axis decision rule can route reconcile /
    derivative / purpose server-side. Best-effort: failures degrade to ``{}``.
    """
    try:
        resp = _get_s3_client().get_object_tagging(
            Bucket=bucket, Key=key, **_version_kwargs(version_id)
        )
        return {t["Key"]: t["Value"] for t in resp.get("TagSet", [])}
    except Exception as e:  # noqa: BLE001 — tagging is best-effort enrichment
        logger.warning("Failed to get object tags", extra={"error": str(e), "key": key})
        return {}


# =============================================================================
# Checksum Acquisition
# =============================================================================


@tracer.capture_method
def _acquire_checksum(
    bucket: str, key: str, version_id: str | None = None
) -> dict[str, str | None]:
    """Acquire the S3-native CRC64NVME checksum — the only dedup algorithm for S3.

    No SHA256/CRC32C/SHA1/MD5/ETag waterfall: when ``ChecksumCRC64NVME`` is absent the
    value is left ``None`` and dedup is deferred to the async generate-on-absent path
    (the Asset Service stores no hash until a CRC64NVME is supplied). The ETag is still
    captured and returned separately for change-detection / diagnostics — it is NOT used
    as a checksum value.

    Returns dict with 'algorithm', 'value', and 'eTag' keys.
    """
    s3 = _get_s3_client()
    result: dict[str, Any] = {"algorithm": None, "value": None, "eTag": None, "native": []}
    logger.debug("Acquiring checksum", extra={"bucket": bucket, "key": key})

    try:
        # GetObjectAttributes is the correct call for the native checksum —
        # it returns the full Checksum block (incl. ChecksumCRC64NVME) directly, whereas
        # HeadObject only surfaces the part checksum for multipart objects.
        attrs = s3.get_object_attributes(
            Bucket=bucket,
            Key=key,
            ObjectAttributes=["Checksum", "ETag"],
            **_version_kwargs(version_id),
        )
    except Exception as e:
        logger.warning(
            "GetObjectAttributes failed for checksum",
            extra={"error": str(e), "key": key},
        )
        return result

    # ETag is retained for diagnostics / change-detection, never as a dedup checksum.
    result["eTag"] = (attrs.get("ETag") or "").strip('"')

    # CRC64NVME is the single S3 dedup algorithm — no fallback waterfall. When absent the
    # value stays None and dedup is deferred to the async generate-on-absent path;
    # registration is NOT blocked on it.
    checksums = attrs.get("Checksum") or {}
    value = checksums.get("ChecksumCRC64NVME")
    if value:
        result["algorithm"] = "CRC64NVME"
        result["value"] = value
    # Every other checksum S3 holds (CRC32 from boto3's default, SHA-256, ...). Never a
    # dedup identity, but with no CRC64NVME the Asset Service compares one of these with
    # the same algorithm and type stored for the replaced version, and can tell a
    # re-upload of the same bytes without reading them (hashless versions).
    result["native"] = _native_checksums(checksums)

    return result


def _native_checksums(checksums: dict) -> list[dict[str, str]]:
    """The non-CRC64NVME entries of a GetObjectAttributes ``Checksum`` block.

    Read generically (every ``Checksum<ALGORITHM>`` key), so algorithms newer than the
    bundled botocore still come through. A composite value carries a ``-<parts>``
    suffix, which is left on: it is part of what makes two values comparable.
    """
    kind = str(checksums.get("ChecksumType") or "FULL_OBJECT").upper()
    found = []
    for name, value in sorted(checksums.items()):
        if not name.startswith("Checksum") or name in ("ChecksumType", "ChecksumCRC64NVME"):
            continue
        if not isinstance(value, str) or not value:
            continue
        found.append({"algorithm": name[len("Checksum") :].upper(), "type": kind, "value": value})
    return found


# =============================================================================
# S3 Event Models
# =============================================================================


class S3Bucket(BaseModel):
    name: str = Field(..., min_length=1)
    arn: str | None = Field(default=None)


class S3Object(BaseModel):
    """``detail.object`` of an S3 EventBridge event.

    EventBridge spells the fields ``etag`` and ``version-id``
    (https://docs.aws.amazon.com/AmazonS3/latest/userguide/ev-events.html). 3.5.0 and
    earlier declared ``eTag`` / ``versionId`` only, so both were silently dropped and
    no object version ever reached the catalog.
    The internal names are still accepted.
    """

    model_config = ConfigDict(populate_by_name=True)

    key: str = Field(..., min_length=1)
    size: int | None = Field(default=None, ge=0)
    eTag: str | None = Field(default=None, validation_alias=AliasChoices("eTag", "etag"))
    versionId: str | None = Field(
        default=None, validation_alias=AliasChoices("versionId", "version-id")
    )
    sequencer: str | None = Field(default=None)
    # Multipart-upload identity. S3 sends it in the detail's
    # ``multipart-upload-event-data`` block (part events, the abort, and the
    # CompleteMultipartUpload ``Object Created``); ``record_handler`` copies it into
    # the object block in EventBridge's kebab-case, so both spellings are accepted.
    uploadId: str | None = Field(
        default=None, validation_alias=AliasChoices("uploadId", "upload-id")
    )
    partNumber: int | None = Field(
        default=None, ge=1, le=10000, validation_alias=AliasChoices("partNumber", "part-number")
    )
    partSize: int | None = Field(
        default=None, ge=0, validation_alias=AliasChoices("partSize", "part-size")
    )
    partETag: str | None = Field(
        default=None, validation_alias=AliasChoices("partETag", "part-etag")
    )

    # No key decoding: the only producer is an EventBridge S3 event, whose
    # ``detail.object.key`` is NOT URL-encoded. Decoding it would turn ``a+b.png`` into
    # ``a b.png`` and ``100%25.png`` into ``100%.png``.

    @field_validator("versionId", mode="before")
    @classmethod
    def unversioned_is_none(cls, v: str | None) -> str | None:
        """An unversioned bucket reports ``"null"`` (or nothing): no object version."""
        return None if v in (None, "", "null") else v

    @field_validator("eTag", mode="before")
    @classmethod
    def strip_quotes(cls, v: str | None) -> str | None:
        return v.strip('"') if isinstance(v, str) else v


class S3EventRecord(BaseModel):
    eventVersion: str = Field(default="2.1")
    eventSource: str = Field(default="aws:s3")
    awsRegion: str
    eventTime: str
    eventName: str
    s3: dict[str, Any]
    #: ``detail.deletion-type``: ``Delete Marker Created`` or ``Permanently Deleted``.
    deletionType: str | None = Field(default=None)
    #: ``detail.object-annotation`` on annotation events. The S3 docs show one
    #: ``{name, size?, etag?}`` object; live events (us-east-1, 2026-11) carry a LIST of
    #: them. Both are accepted; :func:`_annotation_names` reads either.
    objectAnnotation: dict[str, Any] | list[dict[str, Any]] | None = Field(default=None)
    #: ``detail.reason``: the S3 API (PutObject, CopyObject, Lifecycle Expiration, ...).
    reason: str | None = Field(default=None)
    #: ``detail.destination-access-tier`` on ``Object Access Tier Changed`` events.
    destinationAccessTier: str | None = Field(default=None)

    @property
    def bucket(self) -> S3Bucket:
        return S3Bucket(**self.s3.get("bucket", {}))

    @property
    def object(self) -> S3Object:
        return S3Object(**self.s3.get("object", {}))


# =============================================================================
# Event Routing
# =============================================================================

# S3 event name prefixes mapped to handler functions
EVENT_HANDLERS: dict[str, str] = {
    "ObjectCreated:": "handle_object_created",
    # ORDER MATTERS: routing is startswith() in insertion order, and
    # "ObjectRemoved:DeleteMarkerCreated".startswith("ObjectRemoved:Delete") is True —
    # with Delete first, every marker creation routed to the PERMANENT-delete handler
    # and tombstoned with cause=byte_removal, making it unrestorable (found
    # live by the delete/restore suite). The longer, more specific prefix must come first.
    "ObjectRemoved:DeleteMarkerCreated": "handle_delete_marker",
    "ObjectRemoved:Delete": "handle_object_deleted",
    "ObjectRestore:Post": "handle_restore_initiated",
    "ObjectRestore:Completed": "handle_restore_completed",
    "ObjectRestore:Delete": "handle_restore_expired",
    "LifecycleTransition": "handle_lifecycle_transition",
    "IntelligentTiering": "handle_intelligent_tiering",
    "ObjectTagging:Put": "handle_tags_put",
    "ObjectTagging:Delete": "handle_tags_delete",
    "ObjectAcl:Put": "handle_acl_updated",
    "ObjectAnnotation:Put": "handle_annotation_put",
    "ObjectAnnotation:Delete": "handle_annotation_removed",
    # Multipart-upload intake (S3 GetPart): S3's part-created and abort events.
    "MultipartUpload:PartUploaded": "handle_part_uploaded",
    "MultipartUpload:Aborted": "handle_upload_aborted",
}


def route_event(
    record: S3EventRecord,
    overrides: dict[str, Any] | None = None,
    origin: str = "realtime",
) -> dict[str, Any]:
    """Route S3 event to appropriate handler based on eventName.

    ``overrides`` (from a modify-replay ``_overrides`` block) are forwarded only to
    the ObjectCreated ingest handler. ``origin`` (``realtime`` | ``sync``) is
    likewise forwarded so a terminal registration failure is filed under the right origin.
    """
    event_name = record.eventName
    logger.debug(
        "Routing event",
        extra={
            "event_name": event_name,
            "bucket": record.bucket.name,
            "key": record.object.key,
        },
    )

    token = _current_s3_identity.set(
        f"{event_name}|{identity}"
        if (identity := _s3_event_identity(record.bucket.name, record.object))
        else None
    )
    try:
        for prefix, handler_name in EVENT_HANDLERS.items():
            if event_name.startswith(prefix) or event_name == prefix:
                handler_fn = globals().get(handler_name)
                if handler_fn:
                    logger.debug(
                        "Matched handler",
                        extra={"handler": handler_name, "event_name": event_name},
                    )
                    if handler_name == "handle_object_created":
                        return handler_fn(record, overrides=overrides, origin=origin)
                    if handler_name == "handle_part_uploaded":
                        return handler_fn(record, origin=origin)
                    return handler_fn(record)
    finally:
        _current_s3_identity.reset(token)

    logger.info("Unhandled event type", extra={"event_name": event_name})
    return {"action": "ignored", "event": event_name, "status": "skipped"}


# =============================================================================
# Event Handlers
# =============================================================================


@tracer.capture_method
def handle_object_created(
    record: S3EventRecord,
    overrides: dict[str, Any] | None = None,
    origin: str = "realtime",
) -> dict[str, Any]:
    """Handle ObjectCreated events — classify, checksum, and ingest.

    ``overrides`` carries a modify-replay classification/dedup override, applied to
    the registration contract in ``_ingest_to_asset_service``. ``origin`` (``realtime`` |
    ``sync``) rides along so a terminal failure is filed in Human Review under the correct
    origin (sync failures are excluded from realtime health).
    """
    bucket = record.bucket
    obj = record.object

    # Key filter check
    prefix_filter = (CONNECTOR_CONFIG or {}).get("prefixFilter")
    if not matches_prefix_filter(obj.key, prefix_filter):
        logger.debug(
            "Object skipped by key filter",
            extra={"key": obj.key, "filter": prefix_filter},
        )
        metrics.add_metric(name="ObjectsSkipped", unit=MetricUnit.Count, value=1)
        return {"action": "skipped", "reason": "prefix_filter", "key": obj.key}

    # ONE HeadObject up front, reused for both the object's size and its real storage
    # class (it was already being called for the class alone, discarding ContentLength).
    #
    # The size matters because the SYNC/backfill path fabricates its event from an S3
    # Batch Operations manifest task, which carries only key/version/bucket — no size. The
    # sync relay filled that gap with a literal 0, so every backfilled object registered
    # size_bytes=0 (rendering "0 B" on its source_original representation) and was
    # classified against a zero size. HeadObject is the authoritative fallback: the event's
    # own size still wins when it reports one, so the realtime path is unchanged.
    head = _head_object(bucket.name, obj.key, obj.versionId)
    # `or` (not `is None`) on purpose: a 0 from the relay means "unknown", not "empty".
    # A genuinely empty object still resolves to 0 via HeadObject's ContentLength.
    size = obj.size or head.get("ContentLength")

    # Classify the object (enhanced with magic bytes + ffprobe)
    classification = classify_object(obj.key, size, bucket=bucket.name)
    logger.debug(
        "Classification result",
        extra={
            "key": obj.key,
            "mediaType": classification.get("mediaType"),
            "format": classification.get("format"),
            "mimeType": classification.get("mimeType"),
            "confidence": classification.get("confidence"),
            "grouping": classification.get("grouping"),
            "eventSize": obj.size,
            "resolvedSize": size,
        },
    )

    # Acquire the S3-native CRC64NVME checksum
    checksum_info = _acquire_checksum(bucket.name, obj.key, obj.versionId)
    returned = _current_replay_checksum.get() or {}
    if (
        not checksum_info.get("value")
        and returned.get("value")
        and (returned.get("versionId") or None) == (obj.versionId or None)
    ):
        # A held version back from the checksum worker with its CRC64NVME.
        checksum_info = {**checksum_info, "algorithm": "CRC64NVME", "value": returned["value"]}
    logger.debug(
        "Checksum acquired",
        extra={
            "key": obj.key,
            "algorithm": checksum_info.get("algorithm"),
            "has_value": checksum_info.get("value") is not None,
            "eTag": checksum_info.get("eTag"),
        },
    )

    now = datetime.now(UTC).isoformat()
    result = {
        "action": "ingest",
        "storageLocation": _storage_location(
            bucket.name,
            obj.key,
            region=record.awsRegion,
            version_id=obj.versionId,
        ),
        "size": size,
        # The event's ETag first: it names the version this event is about (3.5.1).
        "eTag": obj.eTag or checksum_info.get("eTag"),
        "checksum": {
            "algorithm": checksum_info.get("algorithm"),
            "value": checksum_info.get("value"),
        },
        "versionId": obj.versionId,
        "nativeChecksums": checksum_info.get("native") or [],
        "sequencer": obj.sequencer,
        "classification": classification,
        "objectTags": _fetch_object_tags(bucket.name, obj.key, obj.versionId),
        "versionOf": _read_version_link(bucket.name, obj.key, obj.versionId),
        # When storage wrote this object version: orders it among the asset's versions.
        "objectModifiedAt": _iso(head.get("LastModified")) or record.eventTime,
        "connector": {
            "id": CONNECTOR_ID,
            "tenantId": TENANT_ID,
            "version": DEPLOYED_VERSION,
        },
        "eventTime": record.eventTime,
        "processedAt": now,
        "status": "processed",
    }
    # Carry a modify-replay override into the registration contract.
    if overrides:
        result["_overrides"] = overrides
    # S3 carries the uploadId on CompleteMultipartUpload's Object Created.
    # Informational on the completion registration: identity is the storage_uri.
    if obj.uploadId:
        result["uploadId"] = obj.uploadId
    # Capture the object's REAL S3 storage class at intake (from the HeadObject taken above)
    # so the Asset Service records the true effective_storage_class instead of a hardcoded
    # STANDARD. This also lets a later `copy-object --storage-class` change be reconciled on
    # the NO_OP re-ingest path: a manual/copy class change emits 'Object Created' (reason
    # CopyObject), NOT 'Object Storage Class Changed' (which only S3 Lifecycle transitions
    # emit).
    result["storageLocation"]["storageClass"] = _storage_class_from_head(head)

    hashless = not checksum_info.get("value")

    # Register with the Asset Service (the handler refuses to start without its URL).
    logger.debug(
        "Ingesting to Asset Service",
        extra={"url": ASSET_SERVICE_URL, "key": obj.key},
    )
    asset_id, decision = _ingest_to_asset_service(result, origin=origin)
    registered = result.pop("_registered", None) or {}
    # No native CRC64NVME → the async generate-on-absent compute, after
    # the registration, because the registration decides which kind: a version
    # the Asset Service could not decide without it (hash_pending) is held and
    # comes back with the checksum; any other is registered now and the checksum
    # attached later (best-effort, non-blocking).
    if decision == "hash_pending":
        _hold_for_checksum(
            bucket.name,
            obj.key,
            _register_location(result["storageLocation"]),
            obj.versionId,
            registered,
        )
    elif hashless:
        _enqueue_checksum_compute(
            bucket.name, obj.key, _register_location(result["storageLocation"]), obj.versionId
        )
    # Imported older versions were recorded without a hash (only the current one
    # was read): each gets its own compute, attached to its version row.
    if asset_id and int(registered.get("historyVersions") or 0) > 0:
        for older in _current_history.get() or []:
            vid = (older or {}).get("versionId") if isinstance(older, dict) else None
            if vid:
                _enqueue_checksum_compute(
                    bucket.name,
                    obj.key,
                    _register_location(result["storageLocation"]),
                    vid,
                    history_of=asset_id,
                )
    result["decision"] = decision

    # Publish ObjectIngested — snake_case detail per the Media Lake service event
    # convention; pipeline EventBridge triggers filter on detail.tenant_id /
    # asset_type and the first execution node REQUIRES detail.asset_id.
    #
    # Only decisions that put NEW processable content into the catalog announce
    # an ingest (INGESTED_DECISIONS — each carries an assetId). A quarantined
    # duplicate (duplicate_review), an idempotent re-ingest (no_op), a rejected
    # copy (duplicate_prevented / terminal_rejected), a merged location, a
    # storage-class reconcile, or a pipeline-produced artifact
    # (reconciled / derived_representation) previously still published — without
    # asset_id — fanning out one guaranteed NodePermanentError execution per
    # matching pipeline (every default media pipeline).
    # Suppressing no_op here is also what stops the realtime+sync overlap from
    # running the same pipelines twice for one object.
    #
    should_publish = decision in INGESTED_DECISIONS

    if should_publish:
        # The same gate counts the intake. Emitting ObjectsIngested *before* the
        # registration call counted every object that then failed (raise → partial
        # batch failure → SQS redrive → counted AGAIN) plus every quarantined /
        # no-op decision, so the metric overstated what actually entered the catalog.
        metrics.add_metric(name="ObjectsIngested", unit=MetricUnit.Count, value=1)
        # Per-media-type breakdown is emitted as an ISOLATED metric (single_metric) so the
        # flush-wide dimensions stay exactly {ConnectorId, TenantId, Origin}. That keeps
        # ObjectsIngested + the error metrics queryable by connector+origin for the health
        # realtime error rate (6.1/6.6) — a flush-wide MediaType dimension would fragment
        # them into a per-type dimension set that a {ConnectorId, Origin} query can't match.
        with single_metric(
            name="ObjectsIngestedByType",
            unit=MetricUnit.Count,
            value=1,
            namespace=os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Connectors"),
        ) as m:
            if CONNECTOR_ID:
                m.add_dimension(name="ConnectorId", value=CONNECTOR_ID)
            m.add_dimension(name="MediaType", value=classification["mediaType"])

        logger.debug(
            "Publishing ObjectIngested event",
            extra={
                "key": obj.key,
                "mediaType": classification["mediaType"],
                "size": size,
                "decision": decision,
            },
        )
        ingested_detail: dict[str, Any] = {
            "storage_location": result["storageLocation"],
            "size": size,
            "asset_type": classification["mediaType"],
            "asset_sub_type": classification.get("format", ""),
            "mime_type": classification.get("mimeType", ""),
            # "finalized" when this completes an upload whose first part already
            # announced the asset (ObjectIngestStarted). A trigger that starts runs on
            # both events uses it to start once per object, not twice.
            "ingest_phase": "finalized" if decision == "upload_finalized" else "ingested",
        }
        if asset_id:
            ingested_detail["asset_id"] = asset_id
        # The version this ingest is: pipeline
        # triggers can filter on decision (versions: first_only matches new_asset
        # only), and a run is pinned to this representation version.
        ingested_detail["decision"] = decision
        pin = None
        if registered.get("representationId") and registered.get("versionId"):
            pin = {
                "representationId": str(registered["representationId"]),
                "versionId": str(registered["versionId"]),
            }
            ingested_detail["representation_id"] = pin["representationId"]
            ingested_detail["representation_version_id"] = pin["versionId"]
        if obj.versionId:
            ingested_detail["object_version_id"] = obj.versionId
        # The canonical trigger envelope. The pipelines trigger worker reads the SUBJECT
        # from here and refuses an event without it — a location on the payload is not a
        # subject, because a URI is a cached authorization and storage decision that
        # goes stale. The flat fields above stay for EventBridge rule filtering
        # (detail.asset_type) and for consumers that are not the trigger worker.
        ingested_detail["envelope"] = _build_trigger_envelope(
            origin_kind="connector",
            subject_asset_ids=[asset_id] if asset_id else [],
            params={"connectorId": CONNECTOR_ID},
            representation_pin=pin,
        )
        _publish_connector_event("ObjectIngested", ingested_detail)
        if decision == "upload_finalized":
            # The upload a run may be paused on (wait-for-ingest) has landed: the
            # async job router resumes every run waiting on this asset, and a trigger
            # can also start runs from it. Same envelope as ObjectIngested.
            _publish_connector_event(
                "ObjectIngestCompleted",
                {
                    **ingested_detail,
                    "ingest_status": "completed",
                    "upload_id": result.get("uploadId") or "",
                },
            )
    else:
        metrics.add_metric(name="IngestEventSuppressed", unit=MetricUnit.Count, value=1)
        logger.info(
            "ObjectIngested suppressed — no new content entered the catalog",
            extra={
                "key": obj.key,
                "decision": decision,
                "asset_id": asset_id,
            },
        )

    # Advisory grouping signal: when the object is part of a multi-file set
    # (package root/member or a companion), emit GroupingCandidateDetected so a future
    # merge step has the signal. The connector NEVER coalesces — each object already
    # minted its own Asset above. Emit-only this release (no consumer wired).
    grouping = classification.get("grouping", "standalone")
    if grouping != "standalone":
        grouping_detail: dict[str, Any] = {
            "storage_location": result["storageLocation"],
            "grouping": grouping,
            "group_key": classification.get("groupKey"),
            "media_type": classification["mediaType"],
        }
        if asset_id:
            grouping_detail["asset_id"] = asset_id
        _publish_connector_event("GroupingCandidateDetected", grouping_detail)

    return result


def _current_version(bucket: str, key: str) -> tuple[bool | None, str | None]:
    """``(visible, current S3 version id)`` of the object's latest version.

    HeadObject 200 → visible (with its ``VersionId`` on a versioned bucket);
    404/NoSuchKey (or a 405 on a delete-marker-latest) → not visible; ``(None, None)``
    on any other failure (indeterminate — callers must not guess).
    """
    try:
        head = _get_s3_client().head_object(Bucket=bucket, Key=key)
        vid = head.get("VersionId") if isinstance(head, dict) else None
        return True, (None if vid in (None, "", "null") else vid)
    except Exception as e:  # noqa: BLE001 — classify via the error code
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound", "405", "MethodNotAllowed"):
            return False, None
        logger.warning("HeadObject visibility check failed", extra={"key": key, "error": str(e)})
        return None, None


def _client_error_code(exc: Exception) -> str:
    """The S3 error code of a botocore ``ClientError`` (``""`` for anything else)."""
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", "") or "")


#: GetPart answers that mean "this upload has nothing for us to register", each with
#: the reason recorded on the result. None is retryable: redelivering cannot change it.
#: - NoSuchUpload: aborted, or completed and then overwritten/deleted (unversioned).
#: - NoSuchPart: part 1 is not there (excluded from completion, or never uploaded).
#: - MethodNotAllowed: GetPart is not available for this upload — the upload
#:   predates GetPart's launch, or the request reached an endpoint without it.
_GETPART_SKIP_CODES = {
    "NoSuchUpload": "upload_gone",
    "NoSuchPart": "part_missing",
    "MethodNotAllowed": "getpart_not_allowed",
    "405": "getpart_not_allowed",
}


_MP4_TOP_LEVEL_BOXES = frozenset(
    {
        b"ftyp",
        b"moov",
        b"mdat",
        b"free",
        b"skip",
        b"wide",
        b"uuid",
        b"pdin",
        b"meta",
        b"styp",
        b"sidx",
        b"moof",
    }
)


def decodable_from_start(head: bytes) -> bool:
    """Whether a media file can be decoded from its first bytes, before the rest arrives.

    - MP4/MOV: the ``moov`` index must come before the media (``mdat``); a fragmented
      MP4 (``moof`` fragments) also qualifies. An index at the end cannot be read until
      the last part lands, so such a file is NOT decodable from the start.
    - MPEG-TS (sync byte every 188 bytes) and Matroska/WebM (EBML header): yes; both
      formats are built to be read front to back.
    - Anything else (MXF keeps its index in the footer as often as not): no.
    """
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        return True
    if len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return True
    offset = 0
    seen_moov = False
    while offset + 8 <= len(head):
        size = int.from_bytes(head[offset : offset + 4], "big")
        kind = head[offset + 4 : offset + 8]
        if kind not in _MP4_TOP_LEVEL_BOXES:
            return False
        if kind == b"moov":
            seen_moov = True
        elif kind in (b"mdat", b"moof"):
            return seen_moov
        if size == 1:
            if offset + 16 > len(head):
                return False
            size = int.from_bytes(head[offset + 8 : offset + 16], "big")
        elif size == 0:
            return False  # box runs to the end of the file: no index found before it
        if size < 8:
            return False
        offset += size
    return seen_moov


def _announce_part(record: S3EventRecord, upload_id: str, part_number: int) -> dict[str, Any]:
    """Publish ``ObjectPartReceived`` for a part after the first of a receiving asset."""
    bucket, obj = record.bucket, record.object
    metrics.add_metric(name="PartsObserved", unit=MetricUnit.Count, value=1)
    status, hit = _lookup_asset_by_location(bucket.name, obj.key)
    asset_id = hit.get("assetId") if status == 200 else None
    if asset_id:
        _publish_connector_event(
            "ObjectPartReceived",
            {
                "asset_id": asset_id,
                "storage_location": _storage_location(
                    bucket.name, obj.key, region=record.awsRegion
                ),
                "upload_id": upload_id,
                "part_number": part_number,
                "size": obj.partSize,
                "etag": str(obj.partETag or "").strip('"'),
            },
        )
    return {
        "action": "part_observed",
        "key": obj.key,
        "uploadId": upload_id,
        "partNumber": part_number,
        "assetId": asset_id,
        "status": "processed",
    }


@tracer.capture_method
def handle_part_uploaded(record: S3EventRecord, origin: str = "realtime") -> dict[str, Any]:
    """Register an object from the FIRST PART of its in-progress multipart upload.

    S3 GetPart reads a part before ``CompleteMultipartUpload``. Part 1 is the object's
    head, so it carries everything the object path's checks read from the head: the
    prefix filter (the key), magic-byte typing and ffprobe (the leading bytes). Those
    run here, and the asset is registered with ``uploadStatus: in_progress`` — the
    Asset Service mints it with a ``receiving`` Location and starts no pipelines,
    because the object cannot be read until it exists.

    What is NOT available yet, and arrives with the completion's ``Object Created``
    (``handle_object_created``, which finalizes this same asset): the object's size,
    its CRC64NVME, its storage class, its tags, and a tail read for ffprobe.

    Parts after the first publish ``ObjectPartReceived`` (number, size, ETag) for the
    asset part 1 registered: how much of the upload has landed. The checks have
    already run, so the part's bytes are not read. S3 does not order these events, so
    a later part processed before part 1 has registered the asset finds no asset and
    publishes nothing; it is not retried, because nothing depends on every part being
    announced (the streaming transcode reads the parts itself).
    """
    bucket = record.bucket
    obj = record.object
    upload_id = obj.uploadId
    part_number = obj.partNumber
    if not upload_id or not part_number:
        logger.warning(
            "Part event without uploadId/partNumber — skipping",
            extra={"key": obj.key, "upload_id": upload_id, "part_number": part_number},
        )
        return {"action": "skipped", "reason": "missing_upload_identity", "key": obj.key}

    if not matches_prefix_filter(obj.key, (CONNECTOR_CONFIG or {}).get("prefixFilter")):
        metrics.add_metric(name="ObjectsSkipped", unit=MetricUnit.Count, value=1)
        return {"action": "skipped", "reason": "prefix_filter", "key": obj.key}

    if part_number != 1:
        return _announce_part(record, upload_id, part_number)

    try:
        part = _get_s3_client().get_part(
            Bucket=bucket.name,
            Key=obj.key,
            UploadId=upload_id,
            PartNumber=1,
            Range=f"bytes=0-{PART_PROBE_BYTES - 1}",
        )
    except Exception as e:
        reason = _GETPART_SKIP_CODES.get(_client_error_code(e))
        if reason is None:
            # AccessDenied (no s3:GetIncompleteUpload / kms:Decrypt), throttling, 5xx —
            # retryable or a configuration fault that must be visible: redrive → DLQ.
            raise
        metrics.add_metric(name="PartReadSkipped", unit=MetricUnit.Count, value=1)
        logger.warning(
            "GetPart returned nothing to register",
            extra={"key": obj.key, "upload_id": upload_id, "reason": reason, "error": str(e)},
        )
        return {"action": "skipped", "reason": reason, "key": obj.key, "uploadId": upload_id}

    if part.get("MultipartUploadStatus") == "COMPLETED":
        # The upload finished before this announcement was processed. Its Object
        # Created event registers the whole object; registering from a part now would
        # only describe less than that registration will.
        part["Body"].close()
        return {
            "action": "skipped",
            "reason": "upload_already_completed",
            "key": obj.key,
            "uploadId": upload_id,
        }

    head_bytes = part["Body"].read()
    classification = classify_object(obj.key, size=None, bucket=bucket.name, prefetched=head_bytes)
    logger.debug(
        "Part classification result",
        extra={
            "key": obj.key,
            "mediaType": classification.get("mediaType"),
            "format": classification.get("format"),
            "probe_bytes": len(head_bytes),
            "content_range": part.get("ContentRange"),
        },
    )

    result: dict[str, Any] = {
        "action": "ingest_part",
        "storageLocation": _storage_location(bucket.name, obj.key, region=record.awsRegion),
        "size": None,
        "eTag": None,
        "checksum": {"algorithm": None, "value": None},
        "classification": classification,
        "uploadId": upload_id,
        "uploadStatus": "in_progress",
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID, "version": DEPLOYED_VERSION},
        "eventTime": record.eventTime,
        "processedAt": datetime.now(UTC).isoformat(),
        "status": "processed",
    }
    asset_id, decision = _ingest_to_asset_service(result, origin=origin)
    result["decision"] = decision
    result["assetId"] = asset_id

    if decision == "new_asset" and asset_id:
        metrics.add_metric(name="ObjectsReceiving", unit=MetricUnit.Count, value=1)
        # ObjectIngestStarted, not ObjectIngested: the object does not exist yet, so a
        # pipeline that starts here must be one built for it (a connector-ingest-trigger
        # selecting this event, which can read the arrived parts and then wait for
        # ObjectIngestCompleted). It carries the trigger envelope for exactly that.
        _publish_connector_event(
            "ObjectIngestStarted",
            {
                "asset_id": asset_id,
                "storage_location": result["storageLocation"],
                "upload_id": upload_id,
                "ingest_phase": "started",
                "ingest_status": "receiving",
                "asset_type": classification["mediaType"],
                "asset_sub_type": classification.get("format", ""),
                "mime_type": classification.get("mimeType", ""),
                # Whether the object can be decoded from its beginning before the rest
                # arrives (a streaming transcode can start now), decided from these bytes.
                "decodable_from_start": decodable_from_start(head_bytes),
                "envelope": _build_trigger_envelope(
                    origin_kind="connector",
                    subject_asset_ids=[asset_id],
                    params={"connectorId": CONNECTOR_ID, "uploadId": upload_id},
                ),
            },
        )
    return result


@tracer.capture_method
def handle_upload_aborted(record: S3EventRecord) -> dict[str, Any]:
    """An in-progress multipart upload was aborted.

    If its first part registered an asset, that asset's Location is still
    ``receiving`` and its bytes will now never arrive, so it is marked deleted.

    Reconciled against current S3 state rather than trusted: when an object
    exists at the key, the abort was of a second upload over it (rule U left that
    Location ``available``), and nothing is changed. Indeterminate visibility raises
    for a retry instead of guessing.
    """
    bucket = record.bucket.name
    key = record.object.key
    visible = _object_is_visible(bucket, key)
    if visible is None:
        raise RuntimeError(f"Could not determine whether s3://{bucket}/{key} exists")
    if visible:
        return {"action": "skipped", "reason": "object_exists", "key": key}

    metrics.add_metric(name="UploadsAborted", unit=MetricUnit.Count, value=1)
    _status, hit = _lookup_asset_by_location(bucket, key)
    _patch_location(bucket, key, "mark-deleted", sequencer=record.object.sequencer)
    _publish_connector_event(
        "AssetDeleted",
        {
            "storageLocation": _storage_location(bucket, key),
            "deletionSource": "upload_aborted",
            "uploadId": record.object.uploadId or "",
        },
    )
    if hit.get("assetId"):
        # Fails every run paused on this upload (wait-for-ingest): the bytes it is
        # waiting for will never arrive.
        _publish_connector_event(
            "ObjectIngestAborted",
            {
                "asset_id": hit["assetId"],
                "storage_location": _storage_location(bucket, key),
                "upload_id": record.object.uploadId or "",
                "ingest_phase": "aborted",
                "ingest_status": "aborted",
            },
        )
    return {
        "action": "upload_aborted",
        "storageLocation": _storage_location(bucket, key),
        "uploadId": record.object.uploadId,
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


def _object_is_visible(bucket: str, key: str) -> bool | None:
    """Whether the object's LATEST version is currently visible (reconciliation).

    HeadObject 200 → visible; 404/NoSuchKey (or a 405 on a delete-marker-latest) → not
    visible; ``None`` on any other failure (indeterminate — callers must not guess).
    """
    try:
        _get_s3_client().head_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:  # noqa: BLE001 — classify via the error code
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound", "405", "MethodNotAllowed"):
            return False
        logger.warning("HeadObject visibility check failed", extra={"key": key, "error": str(e)})
        return None


def _handle_version_removed(record: S3EventRecord) -> dict[str, Any] | None:
    """One registered S3 object version was permanently removed; the object remains.

    A versioned ``DeleteObject`` with a version id, or S3 Lifecycle expiring a
    noncurrent version, arrives as "Object Deleted / Permanently Deleted" with the
    removed ``version-id``. 3.5.0 reconciled it as "visible again" and published
    ``AssetFileRestored`` once per expired version.

    Taken only when the removed version is one the catalog registered (by-location's
    ``knownObjectVersionIds``); a removed delete marker is not, and keeps the reappear path
    below. When the removed version was the one being served and the object is still
    visible, the current version is sent so the catalog follows S3 to it. When nothing
    is visible any more, the whole object is gone: ``None`` hands over to deletion.
    Returns ``None`` when this is not a registered-version removal.
    """
    obj = record.object
    if record.deletionType != "Permanently Deleted" or not obj.versionId or not ASSET_SERVICE_URL:
        return None
    status, hit = _lookup_asset_by_location(record.bucket.name, obj.key)
    if status != 200 or not hit.get("assetId") or not hit.get("locationId"):
        return None
    known = {v for v in (hit.get("knownObjectVersionIds") or []) if v}
    if hit.get("objectVersionId"):
        known.add(hit["objectVersionId"])
    if obj.versionId not in known:
        return None
    visible, current_vid = _current_version(record.bucket.name, obj.key)
    if visible is False and obj.versionId == hit.get("objectVersionId"):
        return None  # the served version went and nothing replaced it: a deletion
    if visible is None:
        raise AssetServiceIngestError("Could not read the object's current version; retrying")

    body: dict[str, Any] = {"change": "version-removed", "objectVersionId": obj.versionId}
    if obj.sequencer:
        body["sequencer"] = obj.sequencer
    _asset_service_request("PATCH", f"/assets/{hit['assetId']}/locations/{hit['locationId']}", body)
    metrics.add_metric(name="ObjectVersionsRemoved", unit=MetricUnit.Count, value=1)
    location = _storage_location(record.bucket.name, obj.key, version_id=obj.versionId)
    _publish_connector_event(
        "AssetVersionRemoved",
        {
            "storageLocation": location,
            "removedVersionId": obj.versionId,
            "currentVersionId": current_vid,
            "reason": record.reason or "",
        },
    )
    return {
        "action": "version_removed",
        "storageLocation": location,
        "removedVersionId": obj.versionId,
        "currentVersionId": current_vid,
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_object_deleted(record: S3EventRecord) -> dict[str, Any]:
    """Handle permanent object deletion, ordering-safe against delete-marker events.

    An "Object Deleted / Permanently Deleted" event also fires when a DELETE MARKER is
    removed (the marker version is what got permanently deleted) — after which the
    object is VISIBLE again. Event ordering is not trusted: reconcile against the
    object's CURRENT S3 state. Visible → send the REAPPEARED signal (storage-status
    available → the Asset Service un-tombstones a delete-marker tombstone);
    not visible → genuine deletion → mark-deleted.
    """
    metrics.add_metric(name="ObjectsDeleted", unit=MetricUnit.Count, value=1)

    removed = _handle_version_removed(record)
    if removed is not None:
        return removed

    visible = _object_is_visible(record.bucket.name, record.object.key)
    if visible:
        _patch_location(
            record.bucket.name,
            record.object.key,
            "storage-status",
            {"status": "available"},
            sequencer=record.object.sequencer,
        )
        _publish_connector_event(
            "AssetFileRestored",
            {
                "storageLocation": _storage_location(record.bucket.name, record.object.key),
                "restoreSource": "delete_marker_removed",
            },
        )
        return {
            "action": "reappeared",
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
            "eventTime": record.eventTime,
            "status": "processed",
        }

    _patch_location(
        record.bucket.name,
        record.object.key,
        "mark-deleted",
        sequencer=record.object.sequencer,
    )
    _publish_connector_event(
        "AssetDeleted",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "deletionSource": "user",
        },
    )

    return {
        "action": "delete",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "deletionSource": "user",
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_delete_marker(record: S3EventRecord) -> dict[str, Any]:
    """Handle delete marker creation on versioned buckets."""
    metrics.add_metric(name="DeleteMarkers", unit=MetricUnit.Count, value=1)

    _patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {
            "status": "delete_marker",
            "canRestore": True,
            "objectVersionId": record.object.versionId,
        },
        sequencer=record.object.sequencer,
    )
    _publish_connector_event(
        "AssetFileDeleteMarkerCreated",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "delete_marker",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "deleteMarkerVersionId": record.object.versionId,
        "deletionSource": "user",
        "canRestore": True,
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_restore_initiated(record: S3EventRecord) -> dict[str, Any]:
    """Handle Glacier restore initiation."""
    metrics.add_metric(name="RestoresInitiated", unit=MetricUnit.Count, value=1)

    _patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {"status": "restore_initiated"},
    )
    _publish_connector_event(
        "AssetRestoreInitiated",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_initiated",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_restore_completed(record: S3EventRecord) -> dict[str, Any]:
    """Handle Glacier restore completion.

    The restored copy's expiry (``x-amz-restore`` on HEAD) travels with the status so
    the catalog can read the Location as offline again once it passes, even if the
    ``ObjectRestore:Delete`` event never arrives.
    """
    metrics.add_metric(name="RestoresCompleted", unit=MetricUnit.Count, value=1)

    fields: dict[str, Any] = {"status": "restore_completed"}
    expiry = _restore_expiry_from_head(
        _head_object(record.bucket.name, record.object.key, record.object.versionId)
    )
    if expiry:
        fields["restoreExpiry"] = expiry
    _patch_location(record.bucket.name, record.object.key, "storage-status", fields)
    _publish_connector_event(
        "AssetRestoreCompleted",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_completed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_restore_expired(record: S3EventRecord) -> dict[str, Any]:
    """Handle restored copy expiration."""
    metrics.add_metric(name="RestoresExpired", unit=MetricUnit.Count, value=1)

    _patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {"status": "restore_expired"},
    )
    _publish_connector_event(
        "AssetRestoreExpired",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_expired",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_lifecycle_transition(record: S3EventRecord) -> dict[str, Any]:
    """Handle storage class transition."""
    metrics.add_metric(name="LifecycleTransitions", unit=MetricUnit.Count, value=1)

    _patch_location(
        record.bucket.name,
        record.object.key,
        "storage-class",
        {
            "storageClass": _current_storage_class(
                record.bucket.name, record.object.key, record.object.versionId
            )
        },
    )
    _publish_connector_event(
        "AssetStorageClassChanged",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "transitionSource": "lifecycle",
        },
    )

    return {
        "action": "storage_class_changed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "transitionSource": "lifecycle",
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_intelligent_tiering(record: S3EventRecord) -> dict[str, Any]:
    """Handle Intelligent Tiering events.

    The object's class stays ``INTELLIGENT_TIERING`` across these events; what moves is
    its *access tier*, and Archive Access / Deep Archive Access need a restore before a
    GET. HEAD's ``ArchiveStatus`` names the archive tiers; when it is absent the event's
    destination access tier is used, and failing both the object is in a frequent /
    infrequent tier, which is online.
    """
    metrics.add_metric(name="IntelligentTieringEvents", unit=MetricUnit.Count, value=1)

    head = _head_object(record.bucket.name, record.object.key, record.object.versionId)
    fields: dict[str, Any] = {"storageClass": _storage_class_from_head(head)}
    access_tier = _access_tier_from_head(head) or _access_tier_from_event(record)
    if access_tier:
        fields["accessTier"] = access_tier
    _patch_location(record.bucket.name, record.object.key, "storage-class", fields)
    _publish_connector_event(
        "AssetStorageClassChanged",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "transitionSource": "intelligent_tiering",
        },
    )

    return {
        "action": "storage_class_changed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "transitionSource": "intelligent_tiering",
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_tags_put(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 tag change — emit for downstream reconciliation.

    Connector S3 object tags (key->value) are captured as the asset's ``source_tags``
    at registration (``POST /assets``). The Asset Service exposes no per-object
    source-tags update endpoint (``/assets/{id}/tags`` is editorial label tags), so
    ongoing object-tag changes are emitted as an event rather than PATCHed.
    """
    metrics.add_metric(name="TagSyncEvents", unit=MetricUnit.Count, value=1)

    tags = _fetch_object_tags(record.bucket.name, record.object.key, record.object.versionId)

    _publish_connector_event(
        "AssetTagsSynced",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "tagOperation": "put",
            "tagCount": len(tags),
        },
    )

    return {
        "action": "tags_synced",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "tagOperation": "put",
        "tags": tags,
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_tags_delete(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 tag removal — emit for downstream reconciliation.

    See ``handle_tags_put``: object tags are the asset's ``source_tags`` (set at
    registration), not editorial label tags, so the change is emitted, not PATCHed.
    """
    _publish_connector_event(
        "AssetTagsSynced",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "tagOperation": "delete",
        },
    )

    return {
        "action": "tags_synced",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "tagOperation": "delete",
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


def _annotation_names(value: dict[str, Any] | list[dict[str, Any]] | None) -> list[str]:
    """The annotation names an annotation event carries, from either payload shape."""
    items = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    return [str(item.get("name")) for item in items if isinstance(item, dict) and item.get("name")]


def _restore_version(command: dict[str, Any]) -> dict[str, Any]:
    """Copy an older object version back as the newest.

    ``{"_command": "restore_version", "bucket", "key", "objectVersionId", "assetId",
    "representationId", "versionId"}`` from the connectors service. ``CopyObject`` from
    that version writes a new object version and deletes nothing; the storage
    event it produces registers the copy as the next catalog version, and the
    registration stamps ``restoredFrom`` from the matching hash. Needs this role's
    ``s3:PutObject`` (a ``read_write`` connector); a refusal is terminal and reported.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    object_version_id = str(command.get("objectVersionId") or "")
    if not bucket or not key or not object_version_id:
        logger.warning("restore_version command is incomplete", extra={"command": command})
        return {"action": "restore_version", "status": "skipped", "reason": "incomplete"}
    try:
        resp = _get_s3_client().copy_object(
            Bucket=bucket,
            Key=key,
            CopySource={"Bucket": bucket, "Key": key, "VersionId": object_version_id},
            MetadataDirective="COPY",
            TaggingDirective="COPY",
        )
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__
        metrics.add_metric(name="VersionRestoreFailed", unit=MetricUnit.Count, value=1)
        logger.error(
            "Could not copy the object version back",
            extra={"key": key, "object_version_id": object_version_id, "error": str(e)},
        )
        _publish_connector_event(
            "AssetVersionRestoreFailed",
            {
                "storageLocation": _storage_location(bucket, key, version_id=object_version_id),
                "assetId": command.get("assetId"),
                "representationId": command.get("representationId"),
                "versionId": command.get("versionId"),
                "error": code,
            },
        )
        return {"action": "restore_version", "status": "failed", "error": code}
    new_version = resp.get("VersionId")
    metrics.add_metric(name="VersionsRestored", unit=MetricUnit.Count, value=1)
    logger.info(
        "Copied an object version back as the newest",
        extra={"key": key, "from": object_version_id, "to": new_version},
    )
    return {
        "action": "restore_version",
        "status": "processed",
        "storageLocation": _storage_location(bucket, key, version_id=new_version),
        "restoredObjectVersionId": object_version_id,
        "newObjectVersionId": new_version,
        "assetId": command.get("assetId"),
        "versionId": command.get("versionId"),
    }


# =============================================================================
# Storage tiering commands
# =============================================================================

#: The object tag a colder placement writes; the connector's lifecycle rules filter on it.
TIER_TAG_KEY = "medialake-tier"
#: ``CopyObject`` in one call is capped at 5 GB; larger objects copy by multipart ranges.
COPY_SINGLE_CALL_LIMIT = 5 * 1024 * 1024 * 1024
COPY_PART_SIZE = 1024 * 1024 * 1024


def _error_code(e: Exception) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__


def _tiering_failed(
    command: dict[str, Any], action: str, code: str, message: str
) -> dict[str, Any]:
    """Report a tiering command failure to the asset service (``StorageTierRequestFailed``)."""
    metrics.add_metric(name="StorageTierRequestFailed", unit=MetricUnit.Count, value=1)
    logger.error(
        "Storage tiering command failed",
        extra={"action": action, "key": command.get("key"), "error": code, "detail": message},
    )
    _publish_connector_event(
        "StorageTierRequestFailed",
        {
            "storageLocation": _storage_location(
                str(command.get("bucket") or ""),
                str(command.get("key") or ""),
                version_id=command.get("objectVersionId"),
            ),
            "assetId": command.get("assetId"),
            "representationId": command.get("representationId"),
            "requestId": command.get("requestId"),
            "kind": "retrieve" if action == "restore_archived" else "tier",
            "error": code,
            "message": message,
        },
    )
    return {
        "action": action,
        "status": "failed",
        "error": code,
        "requestId": command.get("requestId"),
    }


def _restore_archived(command: dict[str, Any]) -> dict[str, Any]:
    """``RestoreObject`` so offline bytes become readable (a **retrieval**).

    ``{"_command": "restore_archived", "bucket", "key", "objectVersionId"?, "retrievalTier",
    "days"?, "assetId", "representationId", "requestId"}``. ``days`` is absent for an
    Intelligent-Tiering archive tier (S3 returns the object to Frequent Access for good).

    * ``RestoreAlreadyInProgress`` is success: the bytes are coming.
    * ``InvalidObjectState`` with an "active tier" message means nothing to restore
      (the object is readable): reported as completed, and the catalog is told so.
    * ``GlacierExpeditedRetrievalNotAvailable`` retries once as ``Standard`` and says so.
    The ``ObjectRestore:Completed`` event, or the asset service's sweep, completes the
    request; this command only starts it.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    if not bucket or not key:
        logger.warning("restore_archived command is incomplete", extra={"command": command})
        return {"action": "restore_archived", "status": "skipped", "reason": "incomplete"}
    tier = str(command.get("retrievalTier") or "Standard")
    days = command.get("days")
    version_id = command.get("objectVersionId") or None

    def _request(speed: str) -> dict[str, Any]:
        restore_request: dict[str, Any] = {"GlacierJobParameters": {"Tier": speed}}
        if days is not None:
            restore_request["Days"] = int(days)
        return _get_s3_client().restore_object(
            Bucket=bucket, Key=key, RestoreRequest=restore_request, **_version_kwargs(version_id)
        )

    downgraded = False
    try:
        try:
            _request(tier)
        except Exception as first:  # noqa: BLE001 — classified below
            if (
                _error_code(first) == "GlacierExpeditedRetrievalNotAvailable"
                and tier == "Expedited"
            ):
                tier, downgraded = "Standard", True
                metrics.add_metric(
                    name="RetrievalExpeditedDowngraded", unit=MetricUnit.Count, value=1
                )
                _request(tier)
            else:
                raise
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        code = _error_code(e)
        if code == "RestoreAlreadyInProgress":
            metrics.add_metric(name="RetrievalsAlreadyInProgress", unit=MetricUnit.Count, value=1)
            return {"action": "restore_archived", "status": "processed", "alreadyInProgress": True}
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        if code == "InvalidObjectState":
            # The object is not in an archive tier (or a restore already made it readable):
            # there is nothing to retrieve and the bytes answer a plain GET.
            _patch_location(bucket, key, "storage-status", {"status": "available"})
            return {"action": "restore_archived", "status": "processed", "alreadyReadable": True}
        return _tiering_failed(command, "restore_archived", code, message)
    metrics.add_metric(name="RetrievalsRequested", unit=MetricUnit.Count, value=1)
    _patch_location(bucket, key, "storage-status", {"status": "restore_initiated"})
    if downgraded:
        _publish_connector_event(
            "StorageTierRetrievalDowngraded",
            {
                "storageLocation": _storage_location(bucket, key, version_id=version_id),
                "assetId": command.get("assetId"),
                "representationId": command.get("representationId"),
                "requestId": command.get("requestId"),
                "retrievalTier": tier,
            },
        )
    return {
        "action": "restore_archived",
        "status": "processed",
        "retrievalTier": tier,
        "retrievalTierDowngraded": downgraded,
        "requestId": command.get("requestId"),
    }


def _set_tier(command: dict[str, Any]) -> dict[str, Any]:
    """Tag the object ``medialake-tier=<class>`` so the lifecycle rule moves it.

    Existing tags are kept (``PutObjectTagging`` replaces the whole set, so the current
    set is read first and merged). The ``LifecycleTransition`` event the rule produces
    later is what completes the request.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    target = str(command.get("storageClass") or "").upper()
    if not bucket or not key or not target:
        logger.warning("set_tier command is incomplete", extra={"command": command})
        return {"action": "set_tier", "status": "skipped", "reason": "incomplete"}
    version_id = command.get("objectVersionId") or None
    try:
        tags = _fetch_object_tags(bucket, key, version_id)
        tags[TIER_TAG_KEY] = target
        _get_s3_client().put_object_tagging(
            Bucket=bucket,
            Key=key,
            Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]},
            **_version_kwargs(version_id),
        )
    except Exception as e:  # noqa: BLE001 — reported, never retried into a loop
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "set_tier", _error_code(e), message)
    metrics.add_metric(name="TierTagsWritten", unit=MetricUnit.Count, value=1)
    _patch_location(
        bucket,
        key,
        "storage-class",
        {"storageClass": _current_storage_class(bucket, key, version_id), "tierTag": target},
    )
    return {
        "action": "set_tier",
        "status": "processed",
        "storageClass": target,
        "requestId": command.get("requestId"),
    }


def _copy_class(command: dict[str, Any]) -> dict[str, Any]:
    """Copy the object onto itself with a warmer class.

    If the object is offline and not readable, a ``Standard`` one-day restore is issued
    first and the command ends; the asset service re-sends it when the restore completes.
    Otherwise the object is copied in place with ``StorageClass=<target>``,
    ``MetadataDirective=COPY`` and the ``medialake-tier`` tag removed (so no rule moves it
    back); objects over 5 GB go through multipart ``UploadPartCopy`` ranges. The copy is a
    new object version with the same bytes; its ``ObjectCreated`` registers as the same
    bytes seen again and reconciles the class.
    """
    bucket = str(command.get("bucket") or "")
    key = str(command.get("key") or "")
    target = str(command.get("storageClass") or "").upper()
    if not bucket or not key or not target:
        logger.warning("copy_class command is incomplete", extra={"command": command})
        return {"action": "copy_class", "status": "skipped", "reason": "incomplete"}
    version_id = command.get("objectVersionId") or None
    s3 = _get_s3_client()
    try:
        head = s3.head_object(Bucket=bucket, Key=key, **_version_kwargs(version_id))
    except Exception as e:  # noqa: BLE001 — reported
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "copy_class", _error_code(e), message)
    cls = str(head.get("StorageClass") or "STANDARD").upper()
    restore = str(head.get("Restore") or "")
    archive_status = str(head.get("ArchiveStatus") or "").upper()
    offline = cls in ("GLACIER", "DEEP_ARCHIVE") or (
        cls == "INTELLIGENT_TIERING" and archive_status in ("ARCHIVE_ACCESS", "DEEP_ARCHIVE_ACCESS")
    )
    if offline and 'ongoing-request="false"' not in restore:
        if 'ongoing-request="true"' in restore:
            return {"action": "copy_class", "status": "processed", "restoring": True}
        restore_request: dict[str, Any] = {"GlacierJobParameters": {"Tier": "Standard"}}
        if cls != "INTELLIGENT_TIERING":
            restore_request["Days"] = 1
        try:
            s3.restore_object(
                Bucket=bucket,
                Key=key,
                RestoreRequest=restore_request,
                **_version_kwargs(version_id),
            )
        except Exception as e:  # noqa: BLE001 — reported
            if _error_code(e) != "RestoreAlreadyInProgress":
                message = str(
                    getattr(e, "response", {}).get("Error", {}).get("Message", "")
                ) or str(e)
                return _tiering_failed(command, "copy_class", _error_code(e), message)
        metrics.add_metric(name="WarmerRestoresStarted", unit=MetricUnit.Count, value=1)
        _patch_location(bucket, key, "storage-status", {"status": "restore_initiated"})
        return {"action": "copy_class", "status": "processed", "restoring": True}

    tags = {
        k: v for k, v in _fetch_object_tags(bucket, key, version_id).items() if k != TIER_TAG_KEY
    }
    tagging = "&".join(f"{k}={v}" for k, v in tags.items())
    size = int(head.get("ContentLength") or 0)
    source = {"Bucket": bucket, "Key": key, **({"VersionId": version_id} if version_id else {})}
    try:
        if size <= COPY_SINGLE_CALL_LIMIT:
            resp = s3.copy_object(
                Bucket=bucket,
                Key=key,
                CopySource=source,
                StorageClass=target,
                MetadataDirective="COPY",
                TaggingDirective="REPLACE",
                Tagging=tagging,
            )
            new_version = resp.get("VersionId")
        else:
            new_version = _multipart_copy(s3, bucket, key, source, head, size, target, tagging)
    except Exception as e:  # noqa: BLE001 — reported
        message = str(getattr(e, "response", {}).get("Error", {}).get("Message", "")) or str(e)
        return _tiering_failed(command, "copy_class", _error_code(e), message)
    metrics.add_metric(name="ClassCopies", unit=MetricUnit.Count, value=1)
    logger.info(
        "Copied the object in place with a new storage class",
        extra={"key": key, "storage_class": target, "to": new_version},
    )
    return {
        "action": "copy_class",
        "status": "processed",
        "storageClass": target,
        "newObjectVersionId": new_version,
        "requestId": command.get("requestId"),
    }


def _multipart_copy(s3, bucket, key, source, head, size, target, tagging) -> str | None:  # noqa: PLR0913
    """Copy an object over 5 GB onto itself by ``UploadPartCopy`` ranges."""
    kwargs: dict[str, Any] = {
        "Bucket": bucket,
        "Key": key,
        "StorageClass": target,
        "Tagging": tagging,
        "Metadata": dict(head.get("Metadata") or {}),
    }
    if head.get("ContentType"):
        kwargs["ContentType"] = head["ContentType"]
    upload = s3.create_multipart_upload(**kwargs)
    upload_id = upload["UploadId"]
    parts = []
    try:
        for number, start in enumerate(range(0, size, COPY_PART_SIZE), start=1):
            end = min(start + COPY_PART_SIZE, size) - 1
            part = s3.upload_part_copy(
                Bucket=bucket,
                Key=key,
                CopySource=source,
                CopySourceRange=f"bytes={start}-{end}",
                PartNumber=number,
                UploadId=upload_id,
            )
            parts.append({"ETag": part["CopyPartResult"]["ETag"], "PartNumber": number})
        done = s3.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
        )
    except Exception:
        with contextlib.suppress(Exception):
            s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        raise
    return done.get("VersionId")


_TIER_COMMANDS: dict[str, Any] = {
    "restore_archived": _restore_archived,
    "set_tier": _set_tier,
    "copy_class": _copy_class,
}


@tracer.capture_method
def handle_annotation_put(record: S3EventRecord) -> dict[str, Any]:
    """An annotation was written on an object version.

    Only ``medialake.version-of`` matters: it re-runs registration for the version it
    was written on, so the Asset Service links the object into the named asset (or
    merges the standalone asset it already is into it). Any other annotation is
    acknowledged and ignored.
    """
    names = _annotation_names(record.objectAnnotation)
    if VERSION_LINK_ANNOTATION not in names:
        return {
            "action": "annotation_ignored",
            "annotation": ",".join(names),
            "status": "skipped",
        }
    metrics.add_metric(name="VersionLinkAnnotations", unit=MetricUnit.Count, value=1)
    created = S3EventRecord(
        eventVersion=record.eventVersion,
        eventSource=record.eventSource,
        awsRegion=record.awsRegion,
        eventTime=record.eventTime,
        eventName="ObjectCreated:Annotation",
        s3=record.s3,
    )
    result = handle_object_created(created)
    result["trigger"] = "annotation"
    return result


@tracer.capture_method
def handle_annotation_removed(record: S3EventRecord) -> dict[str, Any]:
    """Removing a version-link annotation does not unlink: recorded only."""
    names = _annotation_names(record.objectAnnotation)
    if VERSION_LINK_ANNOTATION in names:
        logger.info(
            "Version-link annotation removed; the link stays (unlink from the UI)",
            extra={"key": record.object.key},
        )
    return {"action": "annotation_removed", "annotation": ",".join(names), "status": "processed"}


@tracer.capture_method
def handle_acl_updated(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 object ACL update."""
    metrics.add_metric(name="AclUpdateEvents", unit=MetricUnit.Count, value=1)

    return {
        "action": "acl_updated",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


# =============================================================================
# Asset Service Integration Helpers
# =============================================================================


def _lookup_asset_by_location(bucket: str, key: str) -> tuple[int, dict]:  # noqa: ARG001
    """Look up an existing asset by this connector's storage root and the key.

    ``bucket`` is unused: the root already names it (3.6.0).

    The Asset Service wraps payloads in a ``{"data": {...}, "meta": {...}}``
    envelope; this unwraps ``data`` so callers read ``assetId`` / ``locationId``
    directly. Resolves to ``{assetId, representationId, componentId, locationId}``.
    """
    from urllib.parse import quote

    status, body = _asset_service_request(
        "GET",
        f"/assets/by-location?rootId={quote(CONNECTOR_ID, safe='')}&key={quote(key, safe='')}",
    )
    data = body.get("data") if isinstance(body, dict) else None
    return status, data or {}


@tracer.capture_method
def _ingest_to_asset_service(result: dict, origin: str = "realtime") -> tuple[str | None, str]:
    """Register the object via the four-axis decision-rule endpoint.

    3.0.0: ONE idempotent ``POST /assets`` carrying the four-axis
    RegisterAssetRequest. The Asset Service decision rule (keyed on the canonical
    storage_uri + content hash + object tags) routes new_asset / no_op / new_version /
    reconcile / derivative / grouping_candidate server-side — the connector no longer
    looks up by-location or branches between create / replace / patch.

    Returns ``(asset_id, decision)``: the minted/matched ``assetId`` (or ``None``)
    plus the server's decision string, so the caller can decide whether the object
    actually entered the catalog (see ``INGESTED_DECISIONS``) before announcing it
    via ``ObjectIngested``. ``decision`` is ``"disabled"`` when the integration is
    off and ``"terminal_rejected"`` on a terminal 4xx routed to Human Review.

    Raises:
        AssetServiceIngestError: on a TRANSIENT failure — the call times out, is
            unreachable, or returns a 5xx. This propagates to the batch processor so
            the SQS record becomes a partial-batch failure (redrive -> DLQ) instead of
            being silently acknowledged and dropped. A 4xx (permanent rejection) is
            logged and returns no asset id (no retry), leaving the asset unregistered.
    """
    if not ASSET_SERVICE_URL:
        logger.warning(
            "Asset Service integration disabled (ASSET_SERVICE_URL not set) — skipping ingest"
        )
        return None, "disabled"

    classification = to_classification(result.get("classification") or {})
    # Modify-replay override: apply the operator's three-axis correction on top of
    # the (re)classification before it feeds POST /assets.
    overrides = result.get("_overrides") or {}
    class_override = overrides.get("classification") or {}
    for _axis in ("mediaType", "format", "grouping", "groupKey"):
        if class_override.get(_axis) is not None:
            classification[_axis] = class_override[_axis]

    body: dict[str, Any] = {
        "source": "connector",
        "storageLocation": _register_location(result["storageLocation"]),
        "classification": classification,
        "connectorId": CONNECTOR_ID,
    }
    # Forward the object's size (and eTag) so the Asset Service records the
    # representation's size_bytes instead of leaving it null. result["size"]
    # comes from the S3 event / HeadObject at intake.
    if result.get("size") is not None:
        body["size"] = result["size"]
    if result.get("eTag"):
        body["eTag"] = result["eTag"]
    # The S3 ordering token, so the Asset Service can drop an event older than the one
    # it already applied. The
    # object version itself rides the Location (``storageLocation.versionId``).
    if result.get("sequencer"):
        body["sequencer"] = result["sequencer"]
    history = _current_history.get()
    if history:
        # The sync's S3 ``versionId`` is the provider object version on the wire.
        body["history"] = [
            {
                ("objectVersionId" if k == "versionId" else k): v
                for k, v in item.items()
                if v is not None
            }
            for item in history
            if isinstance(item, dict) and item.get("versionId")
        ]
    if VERSION_RETENTION and VERSION_RETENTION.get("max_versions") is not None:
        body["versionRetention"] = {
            "maxVersions": int(VERSION_RETENTION["max_versions"]),
            "source": str(VERSION_RETENTION.get("source") or ""),
        }
    checksum = result.get("checksum") or {}
    if checksum.get("value"):
        body["checksum"] = {
            "algorithm": checksum.get("algorithm", "CRC64NVME"),
            "value": checksum["value"],
        }
    elif not _can_hold_for_checksum():
        # Without a CRC64NVME a same-size version may be the same bytes, and the Asset
        # Service holds it (hash_pending) until the checksum is known. This event
        # cannot be held (it came back once already, or there is no compute queue),
        # so it asks for a decision without the hash.
        body["checksumUnavailable"] = True
    if result.get("nativeChecksums"):
        body["nativeChecksums"] = result["nativeChecksums"]
    object_tags = result.get("objectTags")
    if object_tags:
        body["objectTags"] = object_tags
    if result.get("versionOf"):
        body["versionOf"] = result["versionOf"]
    if result.get("objectModifiedAt"):
        body["objectModifiedAt"] = result["objectModifiedAt"]
    # Multipart-upload intake: a part-time registration says so, which is
    # what makes the Asset Service mint a ``receiving`` Location that starts no
    # pipelines, and finalize it when the completion registration arrives.
    if result.get("uploadId"):
        body["uploadId"] = result["uploadId"]
    if result.get("uploadStatus"):
        body["uploadStatus"] = result["uploadStatus"]
    # A modify-replay dedup override wins over the connector's configured strategy.
    # ALWAYS forward the configured strategy — including independent_copy: the server
    # treats an ABSENT strategy as link_and_review (the default), so the previous
    # skip-independent_copy special case made that strategy unreachable (every
    # same-content ingest quarantined instead of minting a standalone copy).
    strategy = (overrides.get("dedup") or {}).get("strategy") or (CONNECTOR_CONFIG or {}).get(
        "dedupStrategy"
    )
    if strategy:
        body["dedupStrategy"] = strategy

    uri = result["storageLocation"].get("uri")

    # Circuit breaker: if the Asset Service has been failing, fail fast so the
    # SQS message redrives instead of piling load on a struggling service. A breaker-open
    # short-circuit is TRANSIENT (redrives), and the fleet-visible state is exposed to the UI.
    try:
        breaker.guard()
    except breaker.BreakerOpenError:
        metrics.add_metric(name="AssetServiceBreakerOpen", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service breaker OPEN — failing fast for SQS retry",
            extra={"uri": uri},
        )
        raise AssetServiceIngestError("Asset Service circuit breaker is OPEN") from None

    status, resp = _asset_service_request("POST", "/assets", body)
    if status == 0:
        # Connection failure or read timeout — TRANSIENT. Raise so the SQS record is
        # retried (redrive -> DLQ after maxReceiveCount) instead of being silently
        # acknowledged as success and permanently dropped from the catalog.
        breaker.on_failure()
        metrics.add_metric(name="AssetServiceUnavailable", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service unavailable (timeout/connection) — raising for SQS retry",
            extra={"uri": uri},
        )
        raise AssetServiceIngestError("Asset Service unavailable (timeout or connection error)")
    if status >= 500:
        # Server-side error — TRANSIENT. Retry.
        breaker.on_failure()
        metrics.add_metric(name="AssetServiceServerError", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service returned a server error — raising for SQS retry",
            extra={"status": status, "uri": uri, "response": resp},
        )
        raise AssetServiceIngestError(f"Asset Service returned status {status}")

    # A response (2xx or 4xx) means the Asset Service is LIVE — the breaker recovers.
    breaker.on_success()
    refusal_code = (
        (resp.get("error") or {}).get("code") if isinstance(resp.get("error"), dict) else None
    )
    if status == 409 and refusal_code == ROOT_NOT_ACCEPTING:
        # The connector's root does not accept new objects right now. Not a failure:
        # the record is kept and retried later (see ``_defer_root_not_accepting``).
        raise RootNotAcceptingError(str((resp.get("error") or {}).get("message") or ""))
    if status == 410 and refusal_code == ROOT_DELETED:
        # The connector was deleted; nothing will ever register this object through it.
        metrics.add_metric(name="RootDeletedDropped", unit=MetricUnit.Count, value=1)
        logger.warning("Connector deleted; dropping the object", extra={"uri": uri})
        return None, "root_deleted"
    if status < 200 or status >= 300:
        # 4xx — extract the error code and classify it.
        error_code = (
            ((resp.get("error") or {}).get("code") if isinstance(resp.get("error"), dict) else None)
            or resp.get("errorCode")
            or "VALIDATION_ERROR"
        )
        metrics.add_metric(name="AssetServiceRejected", unit=MetricUnit.Count, value=1)

        # A throttling 4xx (429) or a retryable code is transient — raise so the SQS
        # record redrives (retry → Tier-1 DLQ) rather than being escalated on the first try.
        if status == 429 or not failure_store.is_terminal(error_code):
            logger.warning(
                "Asset Service returned a retryable 4xx — raising for SQS retry",
                extra={"status": status, "uri": uri, "error_code": error_code},
            )
            raise AssetServiceIngestError(
                f"Asset Service returned retryable {status} ({error_code})"
            )

        # Terminal — write DIRECTLY to the Human Review store and ack (no retry). If the
        # store write fails, raise so the batch item fails and Tier-1 catches it (no drop).
        try:
            failure_store.write_terminal_failure(
                tenant_id=TENANT_ID,
                connector_id=CONNECTOR_ID,
                storage_uri=uri,
                error_code=error_code,
                original_event=json.dumps(result.get("storageLocation")),
                origin=origin,
            )
            metrics.add_metric(name="TerminalFailureToHumanReview", unit=MetricUnit.Count, value=1)
            logger.error(
                "Asset Service rejected ingest (terminal 4xx) — routed to Human Review",
                extra={"status": status, "uri": uri, "error_code": error_code},
            )
        except Exception as e:
            logger.error(
                "Human Review write failed after terminal 4xx — raising for SQS retry",
                extra={"status": status, "uri": uri, "error": str(e)},
            )
            raise AssetServiceIngestError(
                f"Human Review write failed after terminal {status}: {e}"
            ) from e
        return None, "terminal_rejected"
    data = resp.get("data") or {}
    decision = data.get("decision")
    asset_id = data.get("assetId")
    # Which representation version the registration landed on, for the trigger pin.
    result["_registered"] = data
    logger.info(
        "Registered object via decision rule",
        extra={
            "status": status,
            "decision": decision,
            "asset_id": asset_id,
            "uri": result["storageLocation"].get("uri"),
        },
    )
    return asset_id, str(decision or "")


def _head_object(bucket: str, key: str, version_id: str | None = None) -> dict[str, Any]:
    """HeadObject the object; ``{}`` when the call fails (best-effort).

    One call serves two intake needs — ``ContentLength`` (the authoritative object size,
    which the S3 Batch sync path cannot supply) and ``StorageClass`` — so callers on the
    ingest path take it once and derive both rather than heading the object twice.
    """
    try:
        return _get_s3_client().head_object(Bucket=bucket, Key=key, **_version_kwargs(version_id))
    except Exception as e:  # noqa: BLE001 — best-effort; callers fall back to defaults
        logger.warning("HeadObject failed", extra={"error": str(e), "key": key})
        return {}


def _iso(value: Any) -> str | None:
    """A datetime (HeadObject ``LastModified``) as ISO 8601 UTC, else ``None``."""
    if value is None:
        return None
    if hasattr(value, "astimezone"):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value) or None


def _restore_expiry_from_head(head: dict[str, Any]) -> str | None:
    """The restored copy's expiry from HEAD's ``Restore`` header, as ISO 8601 UTC."""
    header = str(head.get("Restore") or "")
    marker = 'expiry-date="'
    if marker not in header:
        return None
    start = header.index(marker) + len(marker)
    end = header.find('"', start)
    if end <= start:
        return None
    try:
        return _iso(parsedate_to_datetime(header[start:end]))
    except (TypeError, ValueError, IndexError):
        return None


#: Intelligent-Tiering access tiers a Location may record.
_ACCESS_TIERS = frozenset(
    {
        "FREQUENT_ACCESS",
        "INFREQUENT_ACCESS",
        "ARCHIVE_INSTANT_ACCESS",
        "ARCHIVE_ACCESS",
        "DEEP_ARCHIVE_ACCESS",
    }
)


def _access_tier_from_head(head: dict[str, Any]) -> str | None:
    """``ArchiveStatus`` from HEAD (only the two archive access tiers are reported)."""
    status = str(head.get("ArchiveStatus") or "").upper()
    return status if status in _ACCESS_TIERS else None


def _access_tier_from_event(record: S3EventRecord) -> str | None:
    """The destination access tier named by an ``Object Access Tier Changed`` event.

    EventBridge spells it ``destination-access-tier`` (``FREQUENT_ACCESS``,
    ``INFREQUENT_ACCESS``, ``ARCHIVE_INSTANT_ACCESS``, ``ARCHIVE_ACCESS``,
    ``DEEP_ARCHIVE_ACCESS``). Absent on the classic notification shape.
    """
    value = str(record.destinationAccessTier or "").upper().replace("-", "_")
    return value if value in _ACCESS_TIERS else None


def _storage_class_from_head(head: dict[str, Any]) -> str:
    """Storage class from a HeadObject response; default STANDARD.

    S3 omits ``StorageClass`` from HeadObject for STANDARD objects, so absence ==
    STANDARD (as does a failed head, which yields ``{}``).
    """
    return head.get("StorageClass") or "STANDARD"


def _current_storage_class(bucket: str, key: str, version_id: str | None = None) -> str:
    """Return the object's current S3 storage class (HeadObject); default STANDARD.

    Used to populate the per-Location ``storageClass`` on storage-class / tiering
    transitions — the Asset Service requires it for ``change=storage-class``. The
    ingest path instead reuses its own ``_head_object`` result via
    ``_storage_class_from_head`` so it does not head the same object twice.
    """
    return _storage_class_from_head(_head_object(bucket, key, version_id))


def _patch_location(
    bucket: str,
    key: str,
    change: str,
    fields: dict | None = None,
    sequencer: str | None = None,
) -> None:
    """Apply a per-Location storage-state change via the Asset Service.

    Per the pinned asset-service contract, per-Location storage state is a single
    ``PATCH /assets/{assetId}/locations/{locationId}`` with the change discriminator
    in the body (``change`` ∈ ``storage-status`` | ``storage-class`` | ``mark-deleted``).
    The landed Location is resolved from the canonical storage URI via by-location,
    which returns ``{assetId, representationId, componentId, locationId}``.

    ``sequencer`` is the S3 event ordering token; forwarding it lets the Asset Service
    drop an out-of-order or duplicate delete/undelete event (ordering-safety).
    """
    if not ASSET_SERVICE_URL:
        return
    status, hit = _lookup_asset_by_location(bucket, key)
    if status != 200 or not hit.get("assetId") or not hit.get("locationId"):
        return
    body = {"change": change, **(fields or {})}
    if sequencer:
        body["sequencer"] = sequencer
    _asset_service_request("PATCH", f"/assets/{hit['assetId']}/locations/{hit['locationId']}", body)


# =============================================================================
# EventBridge → S3 Event Mapping
# =============================================================================

_EVENTBRIDGE_TO_S3_EVENT: dict[str, str] = {
    "Object Created": "ObjectCreated:Put",
    "Object Deleted": "ObjectRemoved:Delete",
    "Object Restore Initiated": "ObjectRestore:Post",
    "Object Restore Completed": "ObjectRestore:Completed",
    "Object Restore Expired": "ObjectRestore:Delete",
    "Object Tags Added": "ObjectTagging:Put",
    "Object Tags Deleted": "ObjectTagging:Delete",
    "Object Storage Class Changed": "LifecycleTransition",
    "Object Access Tier Changed": "IntelligentTiering",
    "Object ACL Updated": "ObjectAcl:Put",
    "Object Annotation Created": "ObjectAnnotation:Put",
    "Object Annotation Removed": "ObjectAnnotation:Delete",
    # Multipart-upload intake. S3 sends one part-created event per UploadPart
    # and one aborted event per AbortMultipartUpload (no event for
    # CreateMultipartUpload). The provisioner's event pattern routes the same names.
    "Object Multipart Upload Part Created": "MultipartUpload:PartUploaded",
    "Object Multipart Upload Aborted": "MultipartUpload:Aborted",
}


def _map_eventbridge_to_s3_event(detail_type: str) -> str:
    """Map EventBridge detail-type to S3 event name."""
    return _EVENTBRIDGE_TO_S3_EVENT.get(detail_type, f"Unknown:{detail_type}")


def _resolve_event_name(detail_type: str, detail: dict[str, Any]) -> str:
    """Resolve the S3 event name, disambiguating the two "Object Deleted" variants.

    EventBridge's "Object Deleted" covers TWO distinct S3 events distinguished only by
    ``detail["deletion-type"]``: a delete MARKER creation ("Delete Marker Created" — a
    reversible hide on a versioned bucket) vs a permanent version removal ("Permanently
    Deleted"). Collapsing both onto ``ObjectRemoved:Delete`` recorded delete-marker
    tombstones with the wrong cause (byte_removal), which made them unrestorable —
    delete and restore broke.
    """
    if detail_type == "Object Deleted" and detail.get("deletion-type") == "Delete Marker Created":
        return "ObjectRemoved:DeleteMarkerCreated"
    return _map_eventbridge_to_s3_event(detail_type)


# =============================================================================
# SQS Record Handler — EventBridge format only
# =============================================================================


#: ``multipart-upload-event-data`` fields carried onto the object block.
_UPLOAD_EVENT_FIELDS = ("upload-id", "part-number", "part-size", "part-etag")


def _object_with_upload_data(detail: dict[str, Any]) -> dict[str, Any]:
    """The detail's object block plus its multipart-upload identity.

    S3 keeps the upload id (and, on part events, the part number, size and ETag) in
    ``detail.multipart-upload-event-data``, beside the object block rather than in it.
    """
    obj = dict(detail["object"])
    upload = detail.get("multipart-upload-event-data") or {}
    for field in _UPLOAD_EVENT_FIELDS:
        if upload.get(field) is not None:
            obj[field] = upload[field]
    return obj


def record_handler(record: SQSRecord) -> dict[str, Any]:
    """Handle a single SQS record containing an EventBridge S3 event.

    Expected SQS message body structure (EventBridge envelope):
    {
        "version": "0",
        "source": "aws.s3",
        "detail-type": "Object Created",
        "region": "us-east-1",
        "time": "2026-03-14T...",
        "detail": {
            "bucket": {"name": "my-bucket"},
            "object": {"key": "path/file.png", "size": 12345, "etag": "...",
                       "version-id": "...", "sequencer": "..."}
        }
    }

    No other input format is supported.
    """
    message_id = record.message_id
    logger.append_keys(message_id=message_id)

    try:
        body = json.loads(record.body)
    except json.JSONDecodeError as e:
        logger.warning("Invalid JSON in SQS message body", extra={"error": str(e)})
        metrics.add_metric(name="ParseErrors", unit=MetricUnit.Count, value=1)
        raise

    # Per-object invocation timing + origin for the Debug Console stream.
    # Origin precedence: an explicit ``_origin`` on the message body (set by the sync relay)
    # wins over the SQS-ARN heuristic, because a sync backfill is relayed onto the
    # connector's realtime ingestion queue and would otherwise be misread as realtime.
    _t0 = time.perf_counter()
    _origin = body.get("_origin") or _origin_for_arn(getattr(record, "event_source_arn", "") or "")
    _key = ""

    try:
        if body.get("_command") == "restore_version":
            # A platform command, not a storage event.
            return {"status": "success", "results": [_restore_version(body)]}
        if body.get("_command") in _TIER_COMMANDS:
            # A storage-tiering command from the asset service.
            return {"status": "success", "results": [_TIER_COMMANDS[body["_command"]](body)]}
        source = body.get("source", "")
        detail_type = body.get("detail-type", "")
        detail = body.get("detail", {})
        logger.debug(
            "Parsed SQS record",
            extra={
                "source": source,
                "detail_type": detail_type,
                "bucket": detail.get("bucket", {}).get("name", ""),
                "key": detail.get("object", {}).get("key", ""),
                "size": detail.get("object", {}).get("size"),
            },
        )

        if source != "aws.s3":
            logger.warning("Unexpected event source, skipping", extra={"source": source})
            return {"status": "skipped", "reason": "not_s3_event"}

        if "bucket" not in detail or "object" not in detail:
            logger.warning(
                "Missing bucket/object in EventBridge detail",
                extra={"detail_type": detail_type},
            )
            return {"status": "skipped", "reason": "missing_detail_fields"}

        s3_record = S3EventRecord(
            eventVersion="2.1",
            eventSource="aws:s3",
            awsRegion=body.get("region", "us-east-1"),
            eventTime=body.get("time", datetime.now(UTC).isoformat()),
            eventName=_resolve_event_name(detail_type, detail),
            s3={
                "bucket": {"name": detail["bucket"]["name"]},
                "object": _object_with_upload_data(detail),
            },
            deletionType=detail.get("deletion-type"),
            objectAnnotation=detail.get("object-annotation"),
            reason=detail.get("reason"),
            destinationAccessTier=detail.get("destination-access-tier"),
        )

        _key = s3_record.object.key
        logger.info(
            "Processing S3 event",
            extra={
                "bucket": s3_record.bucket.name,
                "key": _key,
                "event_name": s3_record.eventName,
            },
        )

        # Modify-replay overrides travel on the replayed message under `_overrides`.
        token = _current_history.set(body.get("_history") or None)
        queue_url = _queue_url_for_arn(getattr(record, "event_source_arn", "") or "")
        message_token = _current_message.set((body, queue_url) if queue_url else None)
        returned = body.get("_checksum")
        checksum_token = _current_replay_checksum.set(
            returned if isinstance(returned, dict) else None
        )
        try:
            result = route_event(s3_record, overrides=body.get("_overrides"), origin=_origin)
        finally:
            _current_history.reset(token)
            _current_message.reset(message_token)
            _current_replay_checksum.reset(checksum_token)
        # Invocation-stream summary: skipped-by-prefix vs ingested.
        _outcome = (
            "skipped"
            if (isinstance(result, dict) and result.get("action") == "skipped")
            else "ingested"
        )
        _log_invocation(_key, _origin, _outcome, None, _t0)
        return {"status": "success", "results": [result]}

    except RootNotAcceptingError:
        if _key:
            _log_invocation(_key, _origin, "deferred", ROOT_NOT_ACCEPTING, _t0)
        if _defer_root_not_accepting(record):
            return {"status": "deferred"}
        raise
    except Exception as e:
        logger.exception("Failed to process S3 event")
        metrics.add_metric(name="ProcessingErrors", unit=MetricUnit.Count, value=1)
        if _key:
            _log_invocation(_key, _origin, "failed", getattr(e, "error_code", "") or "", _t0)
        raise


# =============================================================================
# Lambda Entry Point
# =============================================================================

# The realtime + manual-sync event-source mappings share this one function, so the native
# per-function Lambda metrics aggregate both. The origin split is therefore
# carried by an origin-tagged custom dimension derived from the delivering SQS queue.
_SYNC_QUEUE_MARKER = "sync"


def _origin_for_arn(arn: str) -> str:
    """Derive the ingest origin (``realtime`` | ``sync``) from an SQS source ARN.

    Defaults to ``realtime`` when the ARN is absent or unrecognised.
    """
    queue_name = (arn or "").rsplit(":", 1)[-1].lower()
    return "sync" if _SYNC_QUEUE_MARKER in queue_name else "realtime"


def _origin_for_event(event: dict[str, Any]) -> str:
    """Derive the ingest origin for a batch from its first record's SQS source ARN.

    A single invocation's records all arrive from one ESM (one queue), so the batch has a
    single origin.
    """
    records = event.get("Records") or []
    arn = (records[0].get("eventSourceARN") or "") if records else ""
    return _origin_for_arn(arn)


def _log_invocation(key: str, origin: str, outcome: str, error_code: str | None, t0: float) -> None:
    """Emit the structured per-object invocation summary the Debug Console stream reads (7.2).

    Flat ``invocation_*`` fields land at the top level of the Powertools JSON log, so a Logs
    Insights query can select them directly. Best-effort — never breaks record processing.
    """
    # Logging must never fail the handler.
    with contextlib.suppress(Exception):
        logger.info(
            "worker.invocation",
            extra={
                "invocation_object_key": key,
                "invocation_origin": origin,
                "invocation_outcome": outcome,
                "invocation_error_code": error_code or "",
                "invocation_duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        )


@logger.inject_lambda_context()
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Main Lambda handler for S3 events via SQS."""
    # Fail-fast: the Worker cannot register anything without the Asset
    # Service target. Abort the whole batch with a clear error rather than silently
    # skipping ingestion — the SQS messages stay on the queue (not dropped) and the
    # misconfiguration is loud.
    if not ASSET_SERVICE_URL:
        logger.error("ASSET_SERVICE_URL is not set — aborting (fail-fast)")
        raise RuntimeError("ASSET_SERVICE_URL is not configured; cannot ingest")
    # Without its settings the Worker would ingest every key, ignoring the connector's
    # filter and duplicate handling. The messages stay on the queue.
    if CONNECTOR_CONFIG is None:
        logger.error("CONNECTOR_CONFIG is not set or is not a JSON object — aborting")
        raise RuntimeError("CONNECTOR_CONFIG is not configured; cannot ingest")

    batch_size = len(event.get("Records", []))
    logger.info(
        "Processing S3 event batch",
        extra={
            "batch_size": batch_size,
            "connector_id": CONNECTOR_ID,
            "version": DEPLOYED_VERSION,
        },
    )
    logger.debug(
        "Handler config",
        extra={
            "asset_service_url": ASSET_SERVICE_URL or "(not set)",
            "connector_config": CONNECTOR_CONFIG,
        },
    )

    tracer.put_annotation("connector_id", CONNECTOR_ID)
    tracer.put_annotation("version", DEPLOYED_VERSION)
    # Tag every metric in this flush with the batch's origin (realtime|sync) so health can
    # read a realtime-only error rate and sync backfills never skew realtime metrics (6.1/6.6).
    origin = _origin_for_event(event)
    tracer.put_annotation("origin", origin)
    metrics.add_dimension(name="Origin", value=origin)
    metrics.add_metric(name="BatchSize", unit=MetricUnit.Count, value=batch_size)

    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
