"""The Asset Service client: signed requests, idempotency keys, defer-on-root-not-accepting."""

import hashlib
import json
import os
import random
import time
import urllib.request
from typing import Any

import worker_runtime
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from caller_proof import add_caller_proof
from identity_proof import IDENTITY_PROOF_HEADER, audience_for_url, mint_identity_proof
from worker_runtime import ASSET_SERVICE_TIMEOUT, TENANT_ID, logger, metrics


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
            attrs = worker_runtime._get_sqs_client().get_queue_attributes(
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
    sqs = worker_runtime._get_sqs_client()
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
    if not worker_runtime.ASSET_SERVICE_URL:
        return 0, {}

    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    url = f"{worker_runtime.ASSET_SERVICE_URL}{path}"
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
        "rootId": worker_runtime.CONNECTOR_ID,
        "key": key,
        "provider": "s3",
        "uri": f"s3://{bucket}/{key}",
        "locator": locator,
    }


def _register_location(location: dict[str, Any]) -> dict[str, Any]:
    """The asset service's Location for ``location``: root, key, version, storage class."""
    out: dict[str, Any] = {
        "rootId": location.get("rootId") or worker_runtime.CONNECTOR_ID,
        "key": location["key"],
    }
    version_id = (location.get("locator") or {}).get("versionId")
    if version_id:
        # The provider's object version; ``versionId`` elsewhere means a catalog version.
        out["objectVersionId"] = version_id
    if location.get("storageClass"):
        out["storageClass"] = location["storageClass"]
    return out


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
        f"/assets/by-location?rootId={quote(worker_runtime.CONNECTOR_ID, safe='')}&key={quote(key, safe='')}",
    )
    data = body.get("data") if isinstance(body, dict) else None
    return status, data or {}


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
    if not worker_runtime.ASSET_SERVICE_URL:
        return
    status, hit = _lookup_asset_by_location(bucket, key)
    if status != 200 or not hit.get("assetId") or not hit.get("locationId"):
        return
    body = {"change": change, **(fields or {})}
    if sequencer:
        body["sequencer"] = sequencer
    _asset_service_request("PATCH", f"/assets/{hit['assetId']}/locations/{hit['locationId']}", body)
