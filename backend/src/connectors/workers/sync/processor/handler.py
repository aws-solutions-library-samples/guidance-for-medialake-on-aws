"""Sync Processor Lambda — compares discovered objects against existing assets.

Invoked by S3 Batch Operations. Each task names a CHUNK FILE of object keys the sync
engine wrote (``manifestMode: chunks``); the processor reads it, checks each object
against the Asset Service, and relays new objects for ingest. Tasks without
``manifestMode`` (a batch job created before chunking) name one object each.

"""

import json
import os
import random
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from infra import sync_failures, sync_job_state

try:
    from domain.prefix_scope import matches_prefix_filter
    from domain.sync_keys import manifest_base
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain.prefix_scope import matches_prefix_filter
    from connectors.domain.sync_keys import manifest_base

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")

RELAY_QUEUE_URL = os.environ.get("RELAY_QUEUE_URL", "")

#: The bucket the sync engine writes chunk files to. A chunk task naming any other
#: bucket, or a key outside this job's ``connector-sync/sync-manifests/{connector}/{job}/chunks/``
#: prefix, is refused without being read.
REPORTS_BUCKET = os.environ.get("REPORTS_BUCKET", "")

#: The sync work queue. In generated-manifest mode S3 Batch only puts each object
#: here; this function's event source on the queue does the work, and that event
#: source's MaximumConcurrency is the sync's concurrency limit (S3 Batch has no
#: concurrency setting, and reserving concurrency both takes it from the account
#: and stalls Batch when it throttles).
SYNC_WORK_QUEUE_URL = os.environ.get("SYNC_WORK_QUEUE_URL", "")

#: Objects looked up at once within one chunk. The lookup is latency-bound on the
#: Asset Service (about 170 ms warm), so a chunk of 100 takes about 2 s instead of 17.
SYNC_CHUNK_CONCURRENCY = max(1, int(os.environ.get("SYNC_CHUNK_CONCURRENCY", "8")))

#: Lookup attempts on a 429 or 5xx answer, with jittered backoff between them. The
#: 5,088-object run on dev saw 134 lookups answered 503 while the account sat at its
#: Lambda concurrency limit; each was retried by S3 Batch as a whole task.
_LOOKUP_ATTEMPTS = 4
_RETRYABLE_LOOKUP_STATUSES = frozenset({429, 500, 502, 503, 504})

dynamodb = boto3.resource("dynamodb")
sqs = boto3.client("sqs")
s3_client = boto3.client("s3")


def _asset_lookup(connector_id: str, key: str, tenant_id: str = "") -> tuple[int, dict]:
    """Resolve an object to its asset id-tuple by the connector's storage root and key.

    Returns (status, {assetId, representationId, componentId, locationId}); the Asset
    Service wraps the payload in a {data, meta} envelope, which is unwrapped here.

    SigV4-signed with ``X-Source-Service`` — the custom authorizer resolves internal
    callers from that header and fails closed without it. ``X-Tenant-ID`` scopes the
    service principal to the connector's tenant: without it the principal defaults to
    tenant "system", the tenant-partitioned LOCPTR lookup misses, and every registered
    object looks "new" (relayed instead of skipped — stats over-count creations; the
    decision rule's no_op is the only thing preventing duplicates).
    """
    if not base_url_configured():
        return 0, {}
    from urllib.parse import quote

    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    url = (
        f"{service_url(ServicePaths.ASSETS, '/by-location')}"
        f"?rootId={quote(connector_id, safe='')}&key={quote(key, safe='')}"
    )
    headers = {"X-Source-Service": "connector-worker"}
    if tenant_id:
        headers["X-Tenant-ID"] = tenant_id
    try:
        creds = BotocoreSession().get_credentials()
        if creds is not None:
            aws_request = AWSRequest(method="GET", url=url, headers=dict(headers))
            region = os.environ.get("AWS_REGION", "us-east-1")
            sign_platform_request(
                aws_request, credentials=creds.get_frozen_credentials(), region=region
            )
            headers = dict(aws_request.headers)
    except Exception as sign_err:  # noqa: BLE001 — an unsigned call just fails closed → relay
        logger.warning("SigV4 signing failed for asset lookup", extra={"error": str(sign_err)})
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        resp = urllib.request.urlopen(req, timeout=10)  # noqa: S310  # nosec B310
        body_bytes = resp.read()
        body = json.loads(body_bytes.decode()) if body_bytes else {}
        data = body.get("data") if isinstance(body, dict) else None
        return resp.status, data or {}
    except urllib.error.HTTPError as e:
        try:
            err_bytes = e.read()
            body = json.loads(err_bytes.decode()) if err_bytes else {}
            data = body.get("data") if isinstance(body, dict) else None
            return e.code, data or {}
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, ConnectionError, OSError):
        return 0, {}


# Not @tracer.capture_method: this runs in worker threads, which have no X-Ray
# segment, so the subsegment would only log "cannot find the current segment".
def _process_object(
    obj: dict[str, Any],
    connector_id: str,
    job_id: str,
    bucket_name: str,
    target_queue_url: str,
    tenant_id: str = "",
    import_history: bool = False,
    max_versions: int = 0,
    version_stats: dict[str, int] | None = None,
    *,
    reasons: dict[str, str] | None = None,
    retry: bool = False,
) -> str:
    """Process a single object — compare with existing asset and decide action.

    ``obj`` is ``{key, versionId?}``; ``versionId`` is the object's current S3 version
    (absent for an unversioned bucket).

    With history import on, ``version_stats`` (when given) accumulates the job's
    version counts: ``versions_imported`` (older versions sent as history),
    ``versions_beyond_retention`` (older versions the retention left out) and
    ``versions_skipped`` (objects already in the catalog, whose history a sync does not
    import).

    Returns: 'skipped', 'new', 'modified', 'history' (known object, older versions
    imported) or 'error'. On 'error' the reason is written to ``reasons[key]``.
    ``retry`` marks an object re-queued from the sync's failed list, so the relay does
    not count it as processed a second time.
    """
    if version_stats is None:
        version_stats = {}
    key = obj.get("key", "")
    version_id = obj.get("versionId")

    # Check if an asset already exists at this S3 location (tenant-scoped). A 429 or
    # 5xx is the platform shedding load, so it is retried here rather than failing
    # the object.
    for attempt in range(_LOOKUP_ATTEMPTS):
        if attempt:
            time.sleep(min(2.0, 0.2 * 2**attempt) * (0.5 + random.random()))  # noqa: S311
        status, existing = _asset_lookup(connector_id, key, tenant_id)
        if status not in _RETRYABLE_LOOKUP_STATUSES:
            break

    # A pending duplicate-review candidate holds the uri: re-relaying it would
    # only no_op against the held pointer, so it is "already accounted for".
    if status == 200 and existing.get("pendingReview"):
        return "skipped"

    if status == 200 and existing.get("assetId"):
        # Compare (uri, versionId). The catalog holds
        # this object at an S3 version: the same one is skipped; a different one means
        # the object changed while its events were missed, so it is re-ingested and
        # the decision rule versions it. Without a version id on either side (an
        # unversioned bucket, a location registered before versions were recorded)
        # nothing is comparable here and the known location is skipped, as before.
        known = {v for v in (existing.get("knownObjectVersionIds") or []) if v}
        if existing.get("objectVersionId"):
            known.add(existing["objectVersionId"])
        history: list[dict[str, Any]] = []
        if import_history and version_id:
            # Older versions the catalog has not recorded are imported for an asset
            # already in the catalog too: inserted in storage order behind
            # the versions newer than them.
            older, beyond = _older_versions(bucket_name, key, version_id, max_versions)
            history = [h for h in older if h.get("versionId") not in known]
            if max_versions == 1:
                beyond, history = beyond + len(history), []
            version_stats["versions_imported"] = version_stats.get("versions_imported", 0) + len(
                history
            )
            version_stats["versions_skipped"] = version_stats.get("versions_skipped", 0) + (
                len(older) - len(history)
            )
            version_stats["versions_beyond_retention"] = (
                version_stats.get("versions_beyond_retention", 0) + beyond
            )
        unchanged = not version_id or not known or version_id in known
        if unchanged and not history:
            return "skipped"
        _send_to_relay(
            {**obj, **({"history": history} if history else {})},
            connector_id,
            job_id,
            bucket_name,
            target_queue_url,
            retry=retry,
        )
        if history:
            metrics.add_metric(
                name="SyncHistoryVersionsImported", unit=MetricUnit.Count, value=len(history)
            )
        if unchanged:
            metrics.add_metric(name="SyncHistoryOnlyObjects", unit=MetricUnit.Count, value=1)
            return "history"
        _add_bytes(version_stats, bucket_name, key, version_id, retry)
        metrics.add_metric(name="SyncModifiedObjects", unit=MetricUnit.Count, value=1)
        return "modified"

    # New (404), unresolved (200 without assetId), or Asset Service unavailable (0) →
    # relay for full ingest; the decision rule dedups idempotently server-side.
    if status in (0, 404) or status == 200:
        history: list[dict[str, Any]] = []
        if import_history and version_id:
            history, beyond = _older_versions(bucket_name, key, version_id, max_versions)
            if max_versions == 1:
                # Only the current version is kept: every older one is beyond retention.
                beyond, history = beyond + len(history), []
            version_stats["versions_imported"] = version_stats.get("versions_imported", 0) + len(
                history
            )
            version_stats["versions_beyond_retention"] = (
                version_stats.get("versions_beyond_retention", 0) + beyond
            )
        _send_to_relay(
            {**obj, **({"history": history} if history else {})},
            connector_id,
            job_id,
            bucket_name,
            target_queue_url,
            retry=retry,
        )
        if history:
            metrics.add_metric(
                name="SyncHistoryVersionsImported", unit=MetricUnit.Count, value=len(history)
            )
        _add_bytes(version_stats, bucket_name, key, version_id, retry)
        return "new"

    logger.warning(
        "Unexpected Asset Service response",
        extra={"status": status, "key": key},
    )
    if reasons is not None:
        reasons[key] = f"asset lookup returned {status}"
    return "error"


def _add_bytes(
    stats: dict[str, int], bucket: str, key: str, version_id: str | None, retry: bool
) -> None:
    """Add a relayed object's bytes to ``stats``.

    shortcut: a retried object (``retry``) is not counted, because the retry path
    does not write bytes; upgrade ``_update_retry_stats`` if retried bytes matter.
    """
    if not retry:
        stats["bytes_processed"] = stats.get("bytes_processed", 0) + _object_size(
            bucket, key, version_id
        )


def _object_size(bucket: str, key: str, version_id: str | None) -> int:
    """Bytes of the object version a sync just handed to the relay; 0 when unknown.

    The sync path carries only ``{key, versionId}``, so the size is read with the one
    S3 permission the processor already has (``s3:ListBucketVersions``). Best-effort:
    a failure counts 0 bytes and never fails the object.
    """
    try:
        for page in s3_client.get_paginator("list_object_versions").paginate(
            Bucket=bucket, Prefix=key
        ):
            for v in page.get("Versions", []):
                if v.get("Key") != key:
                    continue
                if version_id and version_id != "null":
                    if v.get("VersionId") == version_id:
                        return int(v.get("Size") or 0)
                elif v.get("IsLatest"):
                    return int(v.get("Size") or 0)
    except Exception as exc:  # noqa: BLE001 — bytes are best-effort
        logger.warning("Could not read object size", extra={"key": key, "error": str(exc)})
    return 0


def _older_versions(
    bucket: str, key: str, current_version_id: str, max_versions: int
) -> tuple[list[dict[str, Any]], int]:
    """The object's older S3 versions to import as history, oldest first.

    At most ``max_versions - 1`` (the current version is one; 0 means no limit). Delete
    markers are not versions with bytes and are skipped. Listing failures import no
    history rather than failing the object: the current version still registers.

    Returns ``(versions, beyond_retention)``: the second is how many older versions
    the retention left out (job stat ``versions_beyond_retention``).
    """
    try:
        paginator = s3_client.get_paginator("list_object_versions")
        older: list[dict[str, Any]] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=key):
            for version in page.get("Versions", []):
                if version.get("Key") != key or version.get("VersionId") == current_version_id:
                    continue
                if version.get("IsLatest"):
                    continue
                older.append(version)
    except Exception as exc:  # noqa: BLE001 — history is best-effort
        logger.warning("Could not list object versions", extra={"key": key, "error": str(exc)})
        return [], 0
    older.sort(key=lambda v: str(v.get("LastModified") or ""), reverse=True)
    beyond = 0
    if max_versions > 0:
        keep = max(0, max_versions - 1)
        beyond = max(0, len(older) - keep)
        older = older[:keep]
    older.reverse()
    out = []
    for version in older:
        last_modified = version.get("LastModified")
        out.append(
            {
                "versionId": version["VersionId"],
                "size": version.get("Size"),
                "eTag": (version.get("ETag") or "").strip('"') or None,
                "lastModified": (
                    last_modified.isoformat()
                    if hasattr(last_modified, "isoformat")
                    else (str(last_modified) if last_modified else None)
                ),
            }
        )
    return out, beyond


def _send_to_relay(
    obj: dict[str, Any],
    connector_id: str,
    job_id: str,
    bucket_name: str,
    target_queue_url: str,
    *,
    retry: bool = False,
) -> None:
    """Send object to sync relay queue for ingestion."""
    if not RELAY_QUEUE_URL:
        return

    sqs.send_message(
        QueueUrl=RELAY_QUEUE_URL,
        MessageBody=json.dumps(
            {
                "action": "sync_ingest",
                "connectorId": connector_id,
                "jobId": job_id,
                "bucketName": bucket_name,
                "targetQueueUrl": target_queue_url,
                "object": obj,
                # A retried object was already counted as processed (as an error).
                **({"retry": True} if retry else {}),
            }
        ),
        MessageAttributes={
            "connectorId": {"StringValue": connector_id, "DataType": "String"},
        },
    )


def _update_job_stats(
    job_id: str,
    processed: int,  # noqa: ARG001 — relay.py tracks totalObjectsProcessed for RELAYED objects
    new: int,
    modified: int,
    skipped: int,
    errors: int,
    error_chunks: int = 0,
    errors_processed: bool = False,
    versions: dict[str, int] | None = None,
) -> None:
    """Update sync job stats atomically.

    Uses SET with if_not_exists for nested map attributes because DynamoDB ADD does not
    support nested paths (e.g. stats.field). ``total_objects_processed`` is split between
    two writers: the relay increments it per RELAYED (ingested) object; SKIPPED objects
    never reach the relay, so they are counted here — otherwise a sync over an
    already-registered bucket would sit at 0 processed forever and never complete.

    ``error_chunks`` counts chunks that failed BECAUSE of these object errors, so the
    completion monitor does not count the same objects again when S3 Batch reports
    the chunk failed.

    ``errors_processed`` (work-queue mode): a failed object is done too (its lookup
    was retried in-process), so it counts toward ``total_objects_processed``; without
    it a sync with any failed object would never reach its total.
    """
    if not SYNC_JOB_TABLE:
        return
    try:
        table = dynamodb.Table(SYNC_JOB_TABLE)
        table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression=(
                "SET stats.objects_created = if_not_exists(stats.objects_created, :zero) + :new, "
                "stats.objects_updated = "
                "if_not_exists(stats.objects_updated, :zero) + :modified, "
                "stats.objects_skipped = "
                "if_not_exists(stats.objects_skipped, :zero) + :skipped, "
                "stats.total_objects_processed = "
                "if_not_exists(stats.total_objects_processed, :zero) + :done, "
                "stats.#errs = if_not_exists(stats.#errs, :zero) + :errors, "
                "stats.error_chunks = if_not_exists(stats.error_chunks, :zero) + :error_chunks, "
                + "".join(
                    f"stats.{name} = if_not_exists(stats.{name}, :zero) + :{name}, "
                    for name in JOB_COUNTERS
                )
                + "last_updated = :now"
            ),
            ExpressionAttributeNames={"#errs": "errors"},
            ExpressionAttributeValues={
                ":new": new,
                ":modified": modified,
                ":skipped": skipped,
                ":done": skipped + (errors if errors_processed else 0),
                ":errors": errors,
                ":error_chunks": error_chunks,
                **{f":{name}": int((versions or {}).get(name, 0)) for name in JOB_COUNTERS},
                ":zero": 0,
                ":now": datetime.now(UTC).isoformat(),
            },
        )
    except Exception as e:
        logger.warning("Failed to update job stats", extra={"error": str(e)})


#: Per-job version counts; see :func:`_process_object`.
VERSION_STATS = ("versions_imported", "versions_skipped", "versions_beyond_retention")
#: Every per-job counter ``_update_job_stats`` adds: the version counts and the bytes
#: of the objects relayed for ingest.
JOB_COUNTERS = (*VERSION_STATS, "bytes_processed")


def _bucket_from_arn(bucket_arn: str) -> str:
    """``arn:aws:s3:::name`` → ``name`` (S3 Batch task shape)."""
    return (bucket_arn or "").rsplit(":", 1)[-1]


def _task_bucket(task: dict[str, Any]) -> str:
    """The bucket an S3 Batch task names.

    Invocation schema 2.0 (what the engine requests) sends the bucket NAME as
    ``s3Bucket``; schema 1.0 sent ``s3BucketArn``. Reading only the 1.0 field, every
    chunk task on dev looked like it named bucket ``''`` and was refused.
    """
    return task.get("s3Bucket") or _bucket_from_arn(task.get("s3BucketArn", ""))


class _ChunkRefused(Exception):
    """The chunk task can never succeed (outside this job's prefix, or missing)."""


def _read_chunk(task: dict[str, Any], connector_id: str, job_id: str) -> list[dict[str, Any]]:
    """Read and decode the objects a chunk task names: ``{key, versionId?}`` each.

    One line per object, ``<URL-encoded key>\t<version id>``; a line without a tab
    (a chunk written before version ids) names the key only, as does version "null".

    Raises:
        _ChunkRefused: the task names a bucket or key this job did not write, or the
            chunk no longer exists. S3 Batch must not retry it.
        ClientError: any other read failure (throttling, a 5xx); safe to retry, since
            nothing in the chunk has run yet.
    """
    from urllib.parse import unquote, unquote_plus

    bucket = _task_bucket(task)
    chunk_key = unquote_plus(task.get("s3Key", ""))
    expected_prefix = f"{manifest_base(connector_id, job_id)}/chunks/"
    if not REPORTS_BUCKET or bucket != REPORTS_BUCKET:
        raise _ChunkRefused(f"chunk bucket {bucket!r} is not the reports bucket")
    if not connector_id or not job_id or not chunk_key.startswith(expected_prefix):
        raise _ChunkRefused(f"chunk {chunk_key!r} is outside {expected_prefix!r}")
    try:
        body = s3_client.get_object(Bucket=bucket, Key=chunk_key)["Body"].read()
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            raise _ChunkRefused(f"chunk {chunk_key!r} does not exist") from err
        raise
    objs: list[dict[str, Any]] = []
    for line in body.decode("utf-8").splitlines():
        if not line.strip():
            continue
        quoted, _, version_id = line.partition("\t")
        obj: dict[str, Any] = {"key": unquote(quoted)}
        if version_id and version_id != "null":
            obj["versionId"] = version_id
        objs.append(obj)
    return objs


def _parse_filter(raw: Any) -> dict[str, Any] | None:
    """The connector's ``{include, exclude}`` filter as the engine sent it, or None.

    Unreadable text is no filter: the Worker still applies the real one, so a bad value
    can only make the sync's skipped count less exact, never ingest the wrong objects.
    """
    if isinstance(raw, dict):
        return raw or None
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        logger.warning("Unreadable prefixFilter argument; not applied in the sync")
        return None
    return parsed if isinstance(parsed, dict) and parsed else None


def _run_objects(
    objs: list[dict[str, Any]],
    connector_id: str,
    job_id: str,
    bucket_name: str,
    target_queue_url: str,
    tenant_id: str,
    *,
    import_history: bool = False,
    max_versions: int = 0,
    reasons: dict[str, str] | None = None,
    retry: bool = False,
    prefix_filter: dict[str, Any] | None = None,
) -> tuple[dict[str, int], list[str], dict[str, int]]:
    """Process each object, ``SYNC_CHUNK_CONCURRENCY`` at a time.

    An object the connector's ``prefix_filter`` leaves out is counted ``skipped``
    without a catalog lookup or a relay (the Worker would only skip it later, and the
    sync would have counted it as created).

    Returns the outcome counts, the keys that ended in error (each error's reason in
    ``reasons``) and the version counts. One object's exception is counted
    as its error and never stops the others.
    """
    reasons = reasons if reasons is not None else {}

    def _one(obj: dict[str, Any]) -> tuple[str, str, dict[str, int]]:
        stats: dict[str, int] = {}
        key = obj.get("key", "")
        if not key or key.endswith("/"):
            # A folder placeholder. The engine's own listing never yielded these; a
            # Batch-generated manifest does, and registering one would make an
            # asset out of a folder.
            return key, "skipped", stats
        if not matches_prefix_filter(key, prefix_filter):
            return key, "skipped", stats
        try:
            outcome = _process_object(
                obj,
                connector_id,
                job_id,
                bucket_name,
                target_queue_url,
                tenant_id,
                import_history=import_history,
                max_versions=max_versions,
                version_stats=stats,
                reasons=reasons,
                retry=retry,
            )
            return key, outcome, stats
        except Exception as exc:  # noqa: BLE001 — one object must not fail the chunk's others
            logger.exception("Sync object failed", extra={"key": key})
            reasons[key] = f"{type(exc).__name__}: {exc}"[:500]
            return key, "error", stats

    counts = {"new": 0, "modified": 0, "history": 0, "skipped": 0, "error": 0}
    failed: list[str] = []
    versions: dict[str, int] = {}
    workers = min(SYNC_CHUNK_CONCURRENCY, len(objs)) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for key, outcome, stats in pool.map(_one, objs):
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome == "error":
                failed.append(key)
            for name, n in stats.items():
                versions[name] = versions.get(name, 0) + n
    return counts, failed, versions


def _chunk_result(task_id: str, counts: dict[str, int], failed: list[str]) -> dict[str, str]:
    """The S3 Batch result for one processed chunk.

    A chunk with object errors is reported ``PermanentFailure``, not
    ``TemporaryFailure``: S3 Batch would retry the WHOLE chunk and relay its new
    objects a second time. The errors are already counted per object, the lookups
    were already retried, and the failed keys appear in the failed-tasks report.
    """
    summary = " ".join(f"{k}={v}" for k, v in counts.items() if v and k != "error")
    if not failed:
        return {"taskId": task_id, "resultCode": "Succeeded", "resultString": summary or "empty"}
    listed = ", ".join(failed[:5]) + (f" (+{len(failed) - 5} more)" if len(failed) > 5 else "")
    return {
        "taskId": task_id,
        "resultCode": "PermanentFailure",
        "resultString": f"{len(failed)} object(s) failed: {listed}"[:1000],
    }


def _enqueue_object(
    key: str,
    *,
    connector_id: str,
    tenant_id: str,
    job_id: str,
    bucket_name: str,
    target_queue_url: str,
) -> None:
    """Put one object on the sync work queue (generated-manifest mode)."""
    if not SYNC_WORK_QUEUE_URL:
        raise RuntimeError("SYNC_WORK_QUEUE_URL not configured")
    sqs.send_message(
        QueueUrl=SYNC_WORK_QUEUE_URL,
        MessageBody=json.dumps(
            {
                "connectorId": connector_id,
                "tenantId": tenant_id,
                "syncJobId": job_id,
                "bucketName": bucket_name,
                "targetQueueUrl": target_queue_url,
                "key": key,
            }
        ),
    )


def _job_table() -> Any:
    return dynamodb.Table(SYNC_JOB_TABLE)


def _record_failures(job_id: str, failures: dict[str, str]) -> None:
    """Keep each failed key (and why) on the job, so it can be listed and retried."""
    if not failures or not SYNC_JOB_TABLE:
        return
    try:
        sync_failures.record(_job_table(), job_id, failures)
    except Exception as e:  # noqa: BLE001 — the error count still stands
        logger.warning("Failed to record failed sync objects", extra={"error": str(e)})


def _update_retry_stats(job_id: str, *, new: int, skipped: int, recovered: int) -> None:
    """Move recovered objects out of ``errors`` into their outcome.

    They were already counted as processed when they failed, so
    ``total_objects_processed`` does not move (the relay skips retried objects too).
    """
    if not SYNC_JOB_TABLE or not recovered:
        return
    try:
        _job_table().update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression=(
                "SET stats.#errs = stats.#errs - :recovered, "
                "stats.objects_created = if_not_exists(stats.objects_created, :zero) + :new, "
                "stats.objects_skipped = if_not_exists(stats.objects_skipped, :zero) + :skipped, "
                "last_updated = :now"
            ),
            ExpressionAttributeNames={"#errs": "errors"},
            ExpressionAttributeValues={
                ":recovered": recovered,
                ":new": new,
                ":skipped": skipped,
                ":zero": 0,
                ":now": datetime.now(UTC).isoformat(),
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to update retry stats", extra={"error": str(e)})


def _settle_retries(
    job_id: str,
    keys: list[str],
    counts: dict[str, int],
    failed: list[str],
    reasons: dict[str, str],
) -> None:
    """Retried objects: clear the recovered ones, put the rest back as failed."""
    recovered = [k for k in keys if k not in set(failed)]
    _update_retry_stats(
        job_id, new=counts["new"], skipped=counts["skipped"], recovered=len(recovered)
    )
    if not SYNC_JOB_TABLE:
        return
    table = _job_table()
    try:
        sync_failures.clear(table, job_id, recovered)
        for key in failed:
            sync_failures.record_retry_failure(table, job_id, key, reasons.get(key, "unknown"))
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to settle retried sync objects", extra={"error": str(e)})


def _consume_work_queue(event: dict[str, Any]) -> dict[str, Any]:
    """Process objects from the sync work queue, at most MaximumConcurrency at once.

    Messages are grouped by sync, run ``SYNC_CHUNK_CONCURRENCY`` at a time, and each
    sync's stats are written once per batch. A failed object is counted (its lookup
    was already retried) rather than returned to the queue, so the sync can complete;
    only a message that cannot be read goes back, and on to the DLQ.
    """
    groups: dict[tuple[str, str, str, str, str, bool, bool, int, str], list[dict[str, Any]]] = {}
    failures: list[dict[str, str]] = []
    for record in event.get("Records") or []:
        try:
            body = json.loads(record["body"])
            group = (
                body["syncJobId"],
                body["connectorId"],
                body.get("tenantId", ""),
                body["bucketName"],
                body.get("targetQueueUrl", ""),
                bool(body.get("retry")),
                bool(body.get("importHistory")),
                int(body.get("maxVersions") or 0),
                body.get("prefixFilter") or "",
            )
            obj: dict[str, Any] = {"key": body["key"]}
            if body.get("versionId"):
                obj["versionId"] = body["versionId"]
            groups.setdefault(group, []).append(obj)
        except (KeyError, TypeError, ValueError):
            logger.error(
                "Unreadable sync work message", extra={"message_id": record.get("messageId")}
            )
            failures.append({"itemIdentifier": record.get("messageId", "")})

    for (
        job_id,
        connector_id,
        tenant_id,
        bucket_name,
        target_queue_url,
        retry,
        import_history,
        max_versions,
        filter_text,
    ), objs in groups.items():
        keys = [o["key"] for o in objs]
        if SYNC_JOB_TABLE and not sync_job_state.is_live(_job_table(), job_id):
            # The sync was cancelled or its connector erased: ingest nothing for it.
            logger.info(
                "Dropping work of a sync that is gone or cancelled",
                extra={"job_id": job_id, "connector_id": connector_id, "objects": len(keys)},
            )
            metrics.add_metric(name="SyncWorkDropped", unit=MetricUnit.Count, value=len(keys))
            continue
        reasons: dict[str, str] = {}
        counts, failed, versions = _run_objects(
            objs,
            connector_id,
            job_id,
            bucket_name,
            target_queue_url,
            tenant_id,
            import_history=import_history,
            max_versions=max_versions,
            reasons=reasons,
            retry=retry,
            prefix_filter=_parse_filter(filter_text),
        )
        if retry:
            _settle_retries(job_id, keys, counts, failed, reasons)
            logger.info(
                "Sync work batch",
                extra={"job_id": job_id, "objects": len(keys), "retry": True, **counts},
            )
            continue
        _record_failures(job_id, {k: reasons.get(k, "unknown") for k in failed})
        _update_job_stats(
            job_id,
            processed=sum(counts.values()),
            new=counts["new"],
            modified=counts["modified"],
            skipped=counts["skipped"] + counts["history"],
            errors=counts["error"],
            errors_processed=True,
            versions=versions,
        )
        # One line per sync per batch, carrying the job id the live view filters on.
        logger.info(
            "Sync work batch",
            extra={"job_id": job_id, "objects": len(keys), **counts},
        )
        if counts["new"]:
            metrics.add_metric(name="SyncNewObjects", unit=MetricUnit.Count, value=counts["new"])
        if counts["skipped"]:
            metrics.add_metric(
                name="SyncSkippedObjects", unit=MetricUnit.Count, value=counts["skipped"]
            )
    return {"batchItemFailures": failures}


# Event logging is opt-in (POWERTOOLS_LOGGER_LOG_EVENT), as for every worker.
@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Sync Processor handler — invoked by S3 Batch Operations, one chunk per task.

    Payload (InvocationSchemaVersion 2.0): ``{invocationSchemaVersion, invocationId,
    job: {id, userArguments}, tasks: [{taskId, s3Key, s3VersionId, s3BucketArn}]}``.
    The response MUST carry per-task ``results`` with ``resultCode`` ∈ Succeeded /
    TemporaryFailure / PermanentFailure — any other shape fails the task. The response
    MUST also echo the request's schema version: S3 Batch marks every task failed on a
    mismatch, even when the results say Succeeded.
    """
    from urllib.parse import unquote_plus

    if "Records" in event:
        return _consume_work_queue(event)

    invocation_id = event.get("invocationId", "")
    schema_version = event.get("invocationSchemaVersion", "1.0")
    job = event.get("job") or {}
    user_args = job.get("userArguments") or {}
    tasks = event.get("tasks") or []

    connector_id = user_args.get("connectorId", "")
    job_id = user_args.get("syncJobId", "")
    bucket_name = user_args.get("bucketName", "")
    target_queue_url = user_args.get("targetQueueUrl", "")
    tenant_id = user_args.get("tenantId", "")
    chunked = user_args.get("manifestMode") == "chunks"
    queued = user_args.get("manifestMode") == "generated"

    logger.info(
        "Processing sync batch tasks",
        extra={
            "tasks": len(tasks),
            "connector_id": connector_id,
            "job_id": job_id,
            "chunked": chunked,
        },
    )
    tracer.put_annotation("job_id", job_id)

    import_history = str(user_args.get("importHistory", "")).lower() == "true"
    max_versions = int(user_args.get("maxVersions") or 0)
    prefix_filter = _parse_filter(user_args.get("prefixFilter"))
    totals = {"new": 0, "modified": 0, "history": 0, "skipped": 0, "error": 0}
    version_counts: dict[str, int] = {}
    error_chunks = 0
    results: list[dict[str, str]] = []
    for task in tasks:
        task_id = task.get("taskId", "")
        if chunked:
            try:
                keys = _read_chunk(task, connector_id, job_id)
            except _ChunkRefused as refused:
                logger.error("Sync chunk refused", extra={"task": task, "reason": str(refused)})
                results.append(
                    {
                        "taskId": task_id,
                        "resultCode": "PermanentFailure",
                        "resultString": str(refused)[:1000],
                    }
                )
                continue
            except Exception as exc:  # noqa: BLE001 — nothing ran yet; S3 Batch may retry
                logger.warning("Sync chunk read failed", extra={"task": task, "error": str(exc)})
                results.append(
                    {
                        "taskId": task_id,
                        "resultCode": "TemporaryFailure",
                        "resultString": f"chunk read failed: {exc}"[:1000],
                    }
                )
                continue
        elif queued:
            key = unquote_plus(task.get("s3Key", ""))
            if not key or key.endswith("/") or not matches_prefix_filter(key, prefix_filter):
                # A folder placeholder, or a key the connector's filter leaves out:
                # counted as skipped, never queued.
                totals["skipped"] += 1
                results.append(
                    {"taskId": task_id, "resultCode": "Succeeded", "resultString": "skipped"}
                )
                continue
            try:
                _enqueue_object(
                    key,
                    connector_id=connector_id,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    bucket_name=_task_bucket(task) or bucket_name,
                    target_queue_url=target_queue_url,
                )
            except Exception as exc:  # noqa: BLE001 — nothing ran yet; S3 Batch may retry
                logger.warning("Sync enqueue failed", extra={"key": key, "error": str(exc)})
                results.append(
                    {
                        "taskId": task_id,
                        "resultCode": "TemporaryFailure",
                        "resultString": f"enqueue failed: {exc}"[:1000],
                    }
                )
                continue
            results.append({"taskId": task_id, "resultCode": "Succeeded", "resultString": "queued"})
            continue
        else:
            obj: dict[str, Any] = {"key": unquote_plus(task.get("s3Key", ""))}
            version_id = task.get("s3VersionId")
            if version_id and version_id != "null":
                obj["versionId"] = version_id
            keys = [obj]

        bucket = bucket_name if chunked else (_task_bucket(task) or bucket_name)
        reasons: dict[str, str] = {}
        counts, failed, versions = _run_objects(
            keys,
            connector_id,
            job_id,
            bucket,
            target_queue_url,
            tenant_id,
            import_history=import_history,
            max_versions=max_versions,
            reasons=reasons,
            prefix_filter=prefix_filter,
        )
        _record_failures(job_id, {k: reasons.get(k, "unknown") for k in failed})
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v
        for name, n in versions.items():
            version_counts[name] = version_counts.get(name, 0) + n
        if chunked:
            if failed:
                error_chunks += 1
            results.append(_chunk_result(task_id, counts, failed))
        elif failed:
            results.append(
                {
                    "taskId": task_id,
                    "resultCode": "TemporaryFailure",
                    "resultString": "Unexpected Asset Service response",
                }
            )
        else:
            outcome = next(k for k, v in counts.items() if v)
            results.append({"taskId": task_id, "resultCode": "Succeeded", "resultString": outcome})

    if any(totals.values()):
        _update_job_stats(
            job_id,
            processed=sum(totals.values()),
            new=totals["new"],
            modified=totals["modified"],
            skipped=totals["skipped"] + totals["history"],
            errors=totals["error"],
            error_chunks=error_chunks,
            versions=version_counts,
        )
        if totals["new"]:
            metrics.add_metric(name="SyncNewObjects", unit=MetricUnit.Count, value=totals["new"])
        if totals["skipped"]:
            metrics.add_metric(
                name="SyncSkippedObjects", unit=MetricUnit.Count, value=totals["skipped"]
            )

    logger.info("Sync batch complete", extra={"tasks": len(tasks), **totals})
    return {
        "invocationSchemaVersion": schema_version,
        "treatMissingKeysAs": "PermanentFailure",
        "invocationId": invocation_id,
        "results": results,
    }
