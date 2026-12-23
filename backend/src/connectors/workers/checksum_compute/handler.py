"""Async CRC64NVME compute worker.

The realtime Worker, when an object has no native ``ChecksumCRC64NVME``, enqueues a compute
request here (best-effort, non-blocking — registration is never blocked on the hash). This
heavy-profile worker streams the object in chunks, computes the CRC64NVME via AWS CRT, and
re-registers the object through the pinned ``POST /assets`` contract with the checksum now
supplied — so the Asset Service attaches it to the Component / checksum index idempotently
(the same storage_uri + a newly-supplied hash is a no-op-or-update, never a duplicate;
``registration_decision`` rule 4a).

Message body (JSON):
    {"bucket": "...", "key": "...", "storageLocation": {...}, "connectorId": "...",
     "tenantId": "...", "region": "us-east-1"}

The Location sent back is ``{rootId: connectorId, key, versionId?}``: a connector's objects
live in its own storage root. A message from a connector that still sends a URI-shaped
``storageLocation`` is handled the same way, from ``connectorId`` and ``key``.

The message carries no classification, which ``POST /assets`` requires, so the asset already
registered at the location supplies it (see :func:`_post_assets_with_checksum`).

A hash is resumable: the running CRC and the byte offset go to this worker's own queue
when the invocation is about to time out, and the next invocation reads on from there
with a ranged GET, so object size is bounded by nothing but patience.

A ``replay`` message holds a version the Asset Service could not decide without its
checksum (``hash_pending``): the event goes back to the connector Worker
with the checksum instead of being re-registered here, because only the Worker's
registration publishes ``ObjectIngested``.

Runtime assumptions (documented): AWS CRT is present (else the digest is skipped — no wrong
value).
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.crc64nvme import crc64nvme_encode, crc64nvme_function
from domain.hash_outcomes import HashFailureReason, HashState

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message

logger = Logger()
tracer = Tracer()
metrics = Metrics()
processor = BatchProcessor(event_type=EventType.SQS)

CHUNK_SIZE = int(os.environ.get("CRC_CHUNK_SIZE", str(8 * 1024 * 1024)))  # 8 MiB
#: This worker's own queue. With it, a hash that would outrun the invocation stops,
#: saves ``(offset, crc)`` and continues in a new invocation, so no object is too
#: large. Without it the hash runs to completion or to the timeout, as before.
CHECKSUM_COMPUTE_QUEUE_URL = os.environ.get("CHECKSUM_COMPUTE_QUEUE_URL", "")
#: Time left at which a hash stops and continues later.
RESUME_MARGIN_MS = int(os.environ.get("CRC_RESUME_MARGIN_MS", "90000"))
#: S3 errors that mean the bytes being hashed no longer exist as registered.
_GONE_CODES = frozenset(
    {"NoSuchVersion", "NoSuchKey", "PreconditionFailed", "412", "404", "InvalidRange"}
)

#: The invocation's Lambda context, for the time left.
_invocation: dict[str, Any] = {}


def _crc_fn() -> Any:
    """The CRC64NVME update function (``None`` without AWS CRT)."""
    return crc64nvme_function()


class ChecksumComputeError(Exception):
    """Raised on a transient failure so the SQS record redrives (partial-batch failure)."""


def _json_body(raw: bytes) -> dict:
    try:
        parsed = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _signed_call(
    method: str,
    url: str,
    *,
    tenant_id: str,
    region: str,
    body: dict | None = None,
    idempotency_key: str | None = None,
) -> tuple[int, dict]:
    """One SigV4-signed Asset Service call, as ``(status, unwrapped JSON body)``.

    Raises :class:`ChecksumComputeError` — so the record redrives — on a transport
    failure, a 5xx or a 429. Any other status is returned with its body, because only
    the caller knows whether a 404 means "not yet" or "never".
    """
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "X-Tenant-ID": tenant_id,
        # Names which of its bound identities the worker acts as; the authorizer
        # verifies the role from the signed identity proof, not from this header.
        "X-Source-Service": "connector-worker",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    aws_request = AWSRequest(method=method, url=url, data=data, headers=headers)
    creds = BotocoreSession().get_credentials().get_frozen_credentials()
    # Identity proof + SigV4: the authorizer binds this worker's role to connector-worker.
    sign_platform_request(aws_request, credentials=creds, region=region)
    req = urllib.request.Request(url, data=data, headers=dict(aws_request.headers), method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310
            payload = _json_body(resp.read())
            return resp.status, payload.get("data", payload)
    except urllib.error.HTTPError as e:
        if e.code >= 500 or e.code == 429:
            raise ChecksumComputeError(f"Asset Service {e.code} on {method} {url}") from e
        payload = _json_body(e.read())
        return e.code, payload.get("data", payload)
    except (urllib.error.URLError, OSError) as e:
        raise ChecksumComputeError(f"Asset Service unreachable: {e}") from e


def _error_text(payload: dict) -> str:
    """The Asset Service's own explanation of a refusal, for the log line."""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "")[:500]
    return str(payload.get("message") or error or "")[:500]


def _post_assets_with_checksum(
    storage_location: dict,
    checksum_value: str,
    connector_id: str,
    tenant_id: str,
    region: str,
    size: int | None = None,
    version_id: str | None = None,
) -> int:
    """Attach the computed checksum through the pinned POST /assets (SigV4-signed).

    The body has to be one POST /assets accepts. It used to omit ``classification``,
    which the request model requires, so every re-register was refused with 400
    ("classification: Field required") and dropped. The deferred message does not carry
    a classification, so the asset already registered at this location supplies it —
    and the lookup doubles as the check that it IS registered: the Worker enqueues the
    compute before it registers the object, so a 404 here means "not yet" and redrives.

    Returns the final HTTP status; a 4xx is terminal for the caller.
    """
    if version_id:
        # The object version the Worker registered rides the Location.
        storage_location = {**storage_location, "objectVersionId": version_id}
    root_id = storage_location.get("rootId", "")
    key = storage_location.get("key", "")
    uri = f"{root_id}:{key}"  # for logs and the idempotency key; never sent
    where = urllib.parse.urlencode({"rootId": root_id, "key": key})
    status, found = _signed_call(
        "GET",
        f"{service_url(ServicePaths.ASSETS, 'by-location')}?{where}",
        tenant_id=tenant_id,
        region=region,
    )
    if status == 404:
        raise ChecksumComputeError(f"{uri} is not registered yet; redriving the checksum")
    if status >= 400:
        logger.warning(
            "Asset lookup refused for checksum attach (4xx)",
            extra={"status": status, "uri": uri, "error": _error_text(found)},
        )
        return status
    asset_id = found.get("assetId")
    if found.get("pendingReview") or not asset_id:
        # A quarantined duplicate-review candidate holds the uri: there is no asset to
        # attach a hash to until a reviewer resolves it.
        logger.warning(
            "Location held by a pending duplicate-review candidate; checksum not attached",
            extra={"uri": uri},
        )
        return 409

    status, asset = _signed_call(
        "GET", service_url(ServicePaths.ASSETS, asset_id), tenant_id=tenant_id, region=region
    )
    media_type = asset.get("assetType") if status < 400 else None
    if not media_type:
        logger.warning(
            "Could not read the registered asset's media type; checksum not attached",
            extra={"status": status, "uri": uri, "asset_id": asset_id},
        )
        return status if status >= 400 else 422

    body: dict[str, Any] = {
        "source": "connector",
        "storageLocation": storage_location,
        "connectorId": connector_id,
        "classification": {"mediaType": media_type},
        "checksum": {"algorithm": "CRC64NVME", "value": checksum_value},
    }
    if size is not None:
        body["size"] = size
    idem_parts = f"checksum|{uri}|{checksum_value}" + (f"|{version_id}" if version_id else "")
    idem = hashlib.sha256(idem_parts.encode()).hexdigest()
    status, answer = _signed_call(
        "POST",
        service_url(ServicePaths.ASSETS),
        tenant_id=tenant_id,
        region=region,
        body=body,
        idempotency_key=idem,
    )
    if status >= 400:
        # 4xx — permanent; the same body will be refused again. The service's reason is
        # logged with the uri, which the old line (status only) threw away.
        logger.warning(
            "Asset Service rejected checksum re-register (4xx)",
            extra={"status": status, "uri": uri, "error": _error_text(answer)},
        )
        return status
    logger.info(
        "Checksum re-registered",
        extra={
            "uri": uri,
            "decision": answer.get("decision"),
            "hash_attached": answer.get("hashAttached"),
        },
    )
    return status


def _hash_object(
    s3: Any,
    bucket: str,
    key: str,
    version_id: str | None,
    progress: dict,
    crc_fn: Any,
) -> dict:
    """Stream one object version into a running CRC64NVME, resumable at any chunk.

    ``progress`` is ``{offset, crc, size, etag}`` from an earlier invocation (empty to
    start). Returns ``{"state": "done", "checksum", "size"}``, ``{"state": "paused",
    "progress"}`` when the invocation is about to run out of time, or ``{"state":
    "gone"}`` when the version no longer exists or an unversioned object was
    overwritten mid-way (its own event hashes the new bytes).
    """
    offset = int(progress.get("offset") or 0)
    crc = int(progress.get("crc") or 0)
    size = progress.get("size")
    etag = progress.get("etag")
    if size is not None and offset >= int(size):
        return {"state": "done", "checksum": crc64nvme_encode(crc), "size": int(size)}
    kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
    # The version the Worker registered, not whatever is current when this runs: a
    # quick overwrite would otherwise attach the newer bytes' hash to the older
    # registration. An
    # unversioned object is pinned by its ETag across invocations instead.
    if version_id:
        kwargs["VersionId"] = version_id
    elif etag:
        kwargs["IfMatch"] = etag
    if offset:
        kwargs["Range"] = f"bytes={offset}-"
    try:
        resp = s3.get_object(**kwargs)
    except ClientError as e:
        code = (e.response.get("Error") or {}).get("Code", "")
        if code in _GONE_CODES:
            return {"state": "gone", "code": code}
        raise
    if not offset and isinstance(resp.get("ContentLength"), int):
        size = resp["ContentLength"]
    etag = etag or resp.get("ETag")
    body = resp["Body"]
    pausable = bool(CHECKSUM_COMPUTE_QUEUE_URL)
    for chunk in body.iter_chunks(chunk_size=CHUNK_SIZE):
        if not chunk:
            continue
        crc = crc_fn(chunk, crc)
        offset += len(chunk)
        if pausable and _time_left_ms() < RESUME_MARGIN_MS and (size is None or offset < size):
            close = getattr(body, "close", None)
            if callable(close):
                close()
            return {
                "state": "paused",
                "progress": {"offset": offset, "crc": crc, "size": size, "etag": etag},
            }
    return {"state": "done", "checksum": crc64nvme_encode(crc), "size": size if size else offset}


#: Receives after which a held replay stops retrying (the queue's maxReceiveCount is 5).
REPLAY_LAST_ATTEMPT = int(os.environ.get("CRC_REPLAY_LAST_ATTEMPT", "4"))


def _permanent(error: Exception) -> bool:
    """An S3 refusal that a retry will not change (permissions, a missing bucket)."""
    if isinstance(error, ClientError):
        code = (error.response.get("Error") or {}).get("Code", "")
        return code in {"AccessDenied", "NoSuchBucket", "403", "KMS.AccessDeniedException"}
    return False


def _last_attempt(record: SQSRecord) -> bool:
    try:
        count = int((record.attributes.approximate_receive_count) or 0)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return count >= REPLAY_LAST_ATTEMPT


def _time_left_ms() -> int:
    ctx = _invocation.get("context")
    getter = getattr(ctx, "get_remaining_time_in_millis", None)
    return int(getter()) if callable(getter) else 1 << 30


def _sqs() -> Any:
    return boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _continue_later(msg: dict, target: str, progress: dict) -> dict[str, Any]:
    """Send the rest of the work to this worker's own queue, from where it stopped."""
    try:
        send_message(
            CHECKSUM_COMPUTE_QUEUE_URL,
            {**msg, "progress": {**progress, "target": target}},
            tenant_id=msg.get("tenantId") or PLATFORM_TENANT,
            client=_sqs(),
        )
    except Exception as e:  # the record redrives and starts over: slower, never wrong
        raise ChecksumComputeError(f"Could not queue the checksum continuation: {e}") from e
    metrics.add_metric(name="ChecksumComputeContinued", unit=MetricUnit.Count, value=1)
    logger.info(
        "Checksum continues in a new invocation",
        extra={"key": msg.get("key"), "target": target, "offset": progress.get("offset")},
    )
    return {"status": "continued", "target": target, "offset": progress.get("offset")}


def _replay_event(
    replay: dict, checksum: str, size: int | None, version_id: str | None, tenant_id: str
) -> None:
    """Hand the held S3 event back to its connector Worker, now with its checksum."""
    queue_url = str(replay.get("queueUrl") or "")
    body = replay.get("body")
    if not queue_url.startswith("https://sqs.") or not isinstance(body, dict):
        raise ValueError("replay needs the connector queue URL and the original event")
    body = {
        **body,
        "_checksum": {
            "algorithm": "CRC64NVME",
            "value": checksum,
            "versionId": version_id,
            **({"size": size} if size is not None else {}),
        },
    }
    try:
        send_message(queue_url, body, tenant_id=tenant_id or PLATFORM_TENANT, client=_sqs())
    except Exception as e:
        raise ChecksumComputeError(f"Could not return the event to its connector: {e}") from e


def _root_location(sent: dict | None, connector_id: str, key: str) -> dict[str, Any]:
    """The object's Location as the asset service takes it: the connector's root and key."""
    sent = sent if isinstance(sent, dict) else {}
    location: dict[str, Any] = {"rootId": connector_id, "key": key}
    version_id = sent.get("objectVersionId") or (sent.get("locator") or {}).get("versionId")
    if version_id:
        location["objectVersionId"] = version_id
    if sent.get("storageClass"):
        location["storageClass"] = sent["storageClass"]
    return location


@tracer.capture_method
def record_handler(record: SQSRecord) -> dict[str, Any]:
    """Compute the CRC64NVME for one enqueued object and register it with the checksum.

    Plain messages re-register the object with the checksum attached. A ``replay``
    message is a version the Asset Service could not decide without the checksum
    (``hash_pending``): the replaced version is hashed first when it has no hash, then
    the original event goes back to the connector with the checksum, and that
    registration decides the version and starts its pipelines.
    """
    msg = json.loads(record.body)
    bucket = msg["bucket"]
    key = msg["key"]
    connector_id = msg.get("connectorId", "")
    storage_location = _root_location(msg.get("storageLocation"), connector_id, key)
    tenant_id = msg.get("tenantId", "")
    region = msg.get("region") or os.environ.get("AWS_REGION", "us-east-1")
    version_id = msg.get("versionId") or None
    replay = msg.get("replay") if isinstance(msg.get("replay"), dict) else None
    prior_version_id = (replay or {}).get("priorObjectVersionId") or None
    hash_prior = bool(replay and prior_version_id and not replay.get("priorHashed"))

    crc_fn = _crc_fn()
    if crc_fn is None:
        # AWS CRT unavailable — cannot compute; do not retry (a retry runs the same
        # code). Reported as the NAMED terminal reason rather than as "skipped", so
        # the object's hashless state has a cause attached instead of being an
        # absence somebody has to investigate. A held replay would never
        # come back, so the event is returned without a checksum: the version is
        # registered as new rather than lost.
        if replay:
            _replay_event_without_checksum(replay, tenant_id)
        metrics.add_metric(name="ChecksumComputeUnavailable", unit=MetricUnit.Count, value=1)
        logger.warning(
            "CRC64NVME implementation unavailable — terminal",
            extra={"key": key, "reason": HashFailureReason.CRT_UNAVAILABLE.value},
        )
        return {
            "status": "terminal",
            "reason": HashFailureReason.CRT_UNAVAILABLE.value,
            "hash_state": HashState.UNAVAILABLE.value,
        }

    if (not replay or hash_prior) and not base_url_configured():
        # THE MOST MISLEADING OF THE FIVE GAPS. This used to fall
        # through to `return {"status": "computed"}` — the digest was computed,
        # attached to nothing, and the record reported success. Nothing retried,
        # because nothing had failed, and the asset stayed hashless with a
        # successful compute in its history.
        #
        # Terminal rather than retried: an unconfigured base URL does not fix
        # itself, so redriving would burn the object's retries and then DLQ it with
        # a misleading "unreachable" story. Checked before reading: there would be
        # nowhere to put the digest.
        if replay:
            _replay_event_without_checksum(replay, tenant_id)
        metrics.add_metric(name="ChecksumAttachUnconfigured", unit=MetricUnit.Count, value=1)
        logger.error(
            "No Asset Service URL configured — the checksum would attach to nothing",
            extra={
                "key": key,
                "reason": HashFailureReason.CONSUMER_URL_UNCONFIGURED.value,
            },
        )
        return {
            "status": "terminal",
            "reason": HashFailureReason.CONSUMER_URL_UNCONFIGURED.value,
            "hash_state": HashState.UNAVAILABLE.value,
        }

    s3 = boto3.client("s3", region_name=region)
    progress = msg.get("progress") or {}
    computed = dict(msg.get("computed") or {})

    def _hash(target: str, vid: str | None) -> dict:
        state = progress if progress.get("target") == target else {}
        try:
            return _hash_object(s3, bucket, key, vid, state, crc_fn)
        except Exception as e:  # S3 read failure → retry
            if target == "prior" and (_permanent(e) or _last_attempt(record)):
                # Only a better comparison is lost: the held version is still decided.
                logger.warning(
                    "Could not hash the replaced version; deciding without it",
                    extra={"key": key, "version_id": vid, "error": str(e)},
                )
                return {"state": "unreadable"}
            if replay and (_permanent(e) or _last_attempt(record)):
                # A held event must not die with this record: return it without a
                # checksum, and the version is registered as new bytes.
                _replay_event_without_checksum(replay, tenant_id)
                logger.warning(
                    "Could not hash a held version; returned it without a checksum",
                    extra={"key": key, "version_id": vid, "error": str(e)},
                )
                return {"state": "abandoned"}
            raise ChecksumComputeError(f"Failed to stream {bucket}/{key}: {e}") from e

    if "current" not in computed:
        outcome = _hash("current", version_id)
        if outcome["state"] == "paused":
            return _continue_later({**msg, "computed": computed}, "current", outcome["progress"])
        if outcome["state"] == "abandoned":
            return {"status": "terminal", "reason": "unreadable"}
        if outcome["state"] == "gone":
            # Deleted, or overwritten while being read: that change has its own event.
            metrics.add_metric(name="ChecksumComputeSuperseded", unit=MetricUnit.Count, value=1)
            logger.info(
                "Object version gone before its checksum was computed",
                extra={"key": key, "version_id": version_id, "code": outcome.get("code")},
            )
            return {"status": "superseded"}
        computed["current"] = {"value": outcome["checksum"], "size": outcome["size"]}
    current = computed["current"]

    if hash_prior and "prior" not in computed:
        # The replaced version was registered hashless (its own compute has not landed
        # or failed): without its hash the new one has nothing to be compared with.
        outcome = _hash("prior", prior_version_id)
        if outcome["state"] == "paused":
            return _continue_later({**msg, "computed": computed}, "prior", outcome["progress"])
        if outcome["state"] == "done":
            _post_assets_with_checksum(
                storage_location,
                outcome["checksum"],
                connector_id,
                tenant_id,
                region,
                size=outcome["size"],
                version_id=prior_version_id,
            )
        computed["prior"] = outcome["state"]

    if replay:
        _replay_event(replay, current["value"], current.get("size"), version_id, tenant_id)
        metrics.add_metric(name="ChecksumComputeReplayed", unit=MetricUnit.Count, value=1)
        logger.info(
            "Held version returned to its connector with its checksum",
            extra={"key": key, "version_id": version_id},
        )
        return {"status": "replayed"}

    status = _post_assets_with_checksum(
        storage_location,
        current["value"],
        connector_id,
        tenant_id,
        region,
        size=current.get("size"),
        version_id=version_id,
    )
    if status is not None and 400 <= status < 500:
        # A 4xx is permanent — the same body will be rejected again — and it used to
        # leave the digest in a log line and nowhere else. Metered so it is
        # alarmable, and reported as terminal so the outcome is stated.
        metrics.add_metric(name="ChecksumAttachRejected", unit=MetricUnit.Count, value=1)
        return {
            "status": "terminal",
            "reason": HashFailureReason.ATTACH_REJECTED.value,
            "hash_state": HashState.UNAVAILABLE.value,
        }

    metrics.add_metric(name="ChecksumComputed", unit=MetricUnit.Count, value=1)
    logger.info("Computed and re-registered CRC64NVME", extra={"key": key})
    return {"status": "computed"}


def _replay_event_without_checksum(replay: dict, tenant_id: str) -> None:
    """Return a held event with no checksum, so it is registered rather than lost.

    ``_checksum`` with no value tells the Worker not to hold it again.
    """
    queue_url = str(replay.get("queueUrl") or "")
    body = replay.get("body")
    if not queue_url.startswith("https://sqs.") or not isinstance(body, dict):
        return
    try:
        send_message(
            queue_url,
            {**body, "_checksum": {"unavailable": True}},
            tenant_id=tenant_id or PLATFORM_TENANT,
            client=_sqs(),
        )
    except Exception as e:
        raise ChecksumComputeError(f"Could not return the event to its connector: {e}") from e


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext):
    """SQS batch entry — partial-batch failures redrive transient errors (never dropped)."""
    _invocation["context"] = context
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )
