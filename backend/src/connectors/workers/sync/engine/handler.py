"""Sync Engine Lambda — orchestrates S3 Batch Operations for a full sync.

Receives async invocation with {jobId, connectorId, tenantId, bucketName}.
1. Enumerates the connector's bucket/prefix (bounded, paginated LIST) into a
   Batch Operations CSV manifest in the reports bucket
2. Creates an S3 Batch Operations job over the manifest (LambdaInvoke → sync processor)
3. Tracks job progress via the Sync Job Table (completion monitor closes the run)

Checksums are NOT enumerated here: each object's CRC64NVME resolves in the Worker via
GetObjectAttributes, falling back to the async streaming compute worker (awscrt
crc64nvme over chunked GetObject reads) when S3 holds no native digest.

"""

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from infra import sync_intake, sync_job_state

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")
CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
RELAY_QUEUE_URL = os.environ.get("RELAY_QUEUE_URL", "")
ACCOUNT_ID = os.environ.get("ACCOUNT_ID", "")
BATCH_ROLE_ARN = os.environ.get("BATCH_ROLE_ARN", "")
PROCESSOR_LAMBDA_ARN = os.environ.get("PROCESSOR_LAMBDA_ARN", "")
#: The shared reports bucket. Manifests and chunk files go under ``connector-sync/sync-manifests/``
#: and S3 Batch writes completion reports under ``connector-sync/sync-reports/``.
REPORTS_BUCKET = os.environ.get("REPORTS_BUCKET", "")

try:
    from domain.prefix_scope import matches_prefix_filter
    from domain.sync_keys import manifest_base, report_prefix
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain.prefix_scope import matches_prefix_filter
    from connectors.domain.sync_keys import manifest_base, report_prefix

dynamodb = boto3.resource("dynamodb")
s3_client = boto3.client("s3")
s3control = boto3.client("s3control")
lambda_client = boto3.client("lambda")


def _intake_settings() -> sync_intake.IntakeSettings:
    """How this sync's intake Lambda is created (deploy-config ``connector_sync``)."""
    return sync_intake.IntakeSettings(
        resource_prefix=os.environ.get("RESOURCE_PREFIX", ""),
        environment=os.environ.get("ENVIRONMENT", ""),
        role_arn=os.environ.get("SYNC_INTAKE_ROLE_ARN", ""),
        code_bucket=os.environ.get("SYNC_INTAKE_CODE_BUCKET", ""),
        code_key=os.environ.get("SYNC_INTAKE_CODE_KEY", ""),
        log_group=os.environ.get("SYNC_INTAKE_LOG_GROUP", ""),
        work_queue_url=os.environ.get("SYNC_WORK_QUEUE_URL", ""),
        job_table=SYNC_JOB_TABLE,
        reserved_concurrency=int(os.environ.get("SYNC_INTAKE_RESERVED_CONCURRENCY", "300")),
    )


def _sync_wanted(job_id: str, connector_id: str, tenant_id: str) -> bool:
    """False once the connector row is gone or the job was cancelled (a tenant erasure).

    Strongly consistent reads: this decides whether to keep a function holding a
    300-concurrency reservation.
    """
    if CONNECTORS_TABLE:
        connector = dynamodb.Table(CONNECTORS_TABLE).get_item(
            Key={"PK": f"TENANT#{tenant_id}#CONNECTOR#{connector_id}", "SK": "INFO"},
            ConsistentRead=True,
        )
        if not connector.get("Item"):
            return False
    return sync_job_state.is_live(dynamodb.Table(SYNC_JOB_TABLE), job_id, consistent=True)


def _stop_unwanted_sync(job_id: str, intake_name: str, batch_job_id: str | None = None) -> dict:
    """Undo what this sync started: cancel its batch job, delete its intake function."""
    if batch_job_id and ACCOUNT_ID:
        try:
            s3control.update_job_status(
                AccountId=ACCOUNT_ID,
                JobId=batch_job_id,
                RequestedJobStatus="Cancelled",
                StatusUpdateReason="The sync's connector was deleted or the sync was cancelled",
            )
        except Exception as err:  # noqa: BLE001 - the intake is gone next; a Batch job with no target fails
            logger.warning("Could not cancel the batch job", extra={"error": str(err)})
    sync_intake.delete(lambda_client, intake_name)
    logger.info(
        "Sync stopped: its connector is gone or the sync was cancelled",
        extra={"job_id": job_id, "intake_function": intake_name},
    )
    return {"status": "cancelled", "jobId": job_id}


def _provision_intake(job_id: str, connector_id: str, tenant_id: str) -> tuple[str, str]:
    """This sync's intake function: a failed sync's kept one, else a new one.

    Returns ``(function_name, function_arn)``. Reusing a kept function moves it to
    this job, so the old job's expiry cannot delete it while this sync runs.
    """
    table = dynamodb.Table(SYNC_JOB_TABLE)
    kept = sync_intake.find_kept(table, connector_id)
    if kept:
        old_job, name = kept
        arn = lambda_client.get_function(FunctionName=name)["Configuration"]["FunctionArn"]
        table.update_item(
            Key={"PK": f"JOB#{old_job}", "SK": "INFO"},
            UpdateExpression="REMOVE metadata.intake_function, metadata.intake_expires_at",
        )
        logger.info(
            "Reusing a failed sync's intake function",
            extra={"function_name": name, "from_job": old_job, "job_id": job_id},
        )
        return name, arn
    arn = sync_intake.create(
        lambda_client,
        _intake_settings(),
        job_id=job_id,
        connector_id=connector_id,
        tenant_id=tenant_id,
    )
    return arn.rsplit(":", 1)[-1], arn


class SyncJobRepository:
    """Lightweight repository for sync job records."""

    def __init__(self, table_name: str) -> None:
        self._table = dynamodb.Table(table_name)

    def create_job(
        self,
        job_id: str,
        connector_id: str,
        tenant_id: str,
        bucket_name: str,
    ) -> dict[str, Any]:
        """Create a sync job record."""
        now = datetime.now(UTC).isoformat()
        item = {
            "PK": f"JOB#{job_id}",
            "SK": "INFO",
            "job_id": job_id,
            "connector_id": connector_id,
            "tenant_id": tenant_id,
            "bucket_name": bucket_name,
            "status": "pending",
            "status_message": None,
            "metadata": {},
            "stats": {
                "total_objects_scanned": 0,
                "total_objects_to_process": 0,
                "total_objects_processed": 0,
                "objects_created": 0,
                "objects_updated": 0,
                "errors": 0,
            },
            "create_time": now,
            "last_updated": now,
            "GSI1PK": f"CONNECTOR#{connector_id}",
            "GSI1SK": now,
        }
        item = {k: v for k, v in item.items() if v is not None}
        self._table.put_item(Item=item)
        return item

    def update_status(
        self,
        job_id: str,
        status: str,
        status_message: str | None = None,
        metadata: dict | None = None,
        stats: dict | None = None,
        require_live: bool = False,
    ) -> None:
        """Update job status and optional fields.

        ``require_live`` refuses the write (``ConditionalCheckFailedException``) when the
        row is gone or cancelled, so an erased or cancelled sync is never revived.
        """
        now = datetime.now(UTC).isoformat()
        set_parts = ["#s = :status", "last_updated = :now"]
        expr_values: dict[str, Any] = {":status": status, ":now": now}
        expr_names = {"#s": "status"}

        if status_message:
            set_parts.append("status_message = :msg")
            expr_values[":msg"] = status_message
        if metadata:
            set_parts.append("metadata = :meta")
            expr_values[":meta"] = metadata
        if stats:
            set_parts.append("stats = :stats")
            expr_values[":stats"] = stats

        condition: dict[str, Any] = {}
        if require_live:
            condition = {"ConditionExpression": "attribute_exists(PK) AND #s <> :cancelled"}
            expr_values[":cancelled"] = "cancelled"
        self._table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression=f"SET {', '.join(set_parts)}",
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            **condition,
        )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Get a sync job by ID."""
        resp = self._table.get_item(Key={"PK": f"JOB#{job_id}", "SK": "INFO"})
        return resp.get("Item")


def _get_connector(connector_id: str, tenant_id: str) -> dict[str, Any] | None:
    """Fetch connector record from connectors table."""
    if not CONNECTORS_TABLE:
        return None
    table = dynamodb.Table(CONNECTORS_TABLE)
    pk = f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"
    resp = table.get_item(Key={"PK": pk, "SK": "INFO"})
    return resp.get("Item")


def _refresh_retention_for_sync(connector: dict[str, Any] | None) -> dict[str, Any]:
    """Re-evaluate the retention in force before this sync uses it.

    A bucket lifecycle edit emits no S3 event, so a sync, which acts on the count,
    reads the bucket again first. A change is stored, pushed to the Worker's
    ``VERSION_RETENTION`` and published as ``ConnectorVersionRetentionChanged`` (the
    audit record). Any failure keeps the stored policy: a sync never fails over this.
    """
    if not connector:
        return {}
    current = connector.get("effective_version_retention") or {}
    try:
        try:
            from domain import version_retention as vr  # noqa: PLC0415
        except ImportError:  # pragma: no cover - test path (backend/src root)
            from connectors.domain import version_retention as vr  # noqa: PLC0415

        account = str(connector.get("deployment_account_id") or "")
        if account and ACCOUNT_ID and account != ACCOUNT_ID:
            return current  # cross-account: re-read when the connector is updated
        region = (
            (connector.get("config") or {}).get("bucketRegion")
            or connector.get("bucket_region")
            or os.environ.get("AWS_REGION")
        )
        policy = vr.effective_policy(connector, s3_client=boto3.client("s3", region_name=region))
        if not vr.policy_changed(current, policy):
            return current
        dynamodb.Table(CONNECTORS_TABLE).update_item(
            Key={
                "PK": f"TENANT#{connector['tenant_id']}#CONNECTOR#{connector['connector_id']}",
                "SK": "INFO",
            },
            UpdateExpression="SET #e = :p",
            ExpressionAttributeNames={"#e": vr.EFFECTIVE_FIELD},
            ExpressionAttributeValues={":p": policy},
        )
        if connector.get("lambda_function_name"):
            _push_worker_retention(connector["lambda_function_name"], policy)
        from shared_utilities.events import publish_detail  # noqa: PLC0415

        publish_detail(
            "media-lake.connectors",
            vr.RETENTION_CHANGED,
            vr.retention_changed_detail(connector, current, policy, trigger="sync"),
            tenant_id=connector.get("tenant_id"),
            event_bus_name=os.environ.get("EVENT_BUS_NAME"),
        )
        logger.info(
            "Effective version retention changed at sync",
            extra={"connector_id": connector.get("connector_id"), "policy": policy},
        )
        return policy
    except Exception:  # noqa: BLE001 — the stored policy stands
        logger.exception(
            "Retention not re-evaluated at sync",
            extra={"connector_id": connector.get("connector_id")},
        )
        return current


def _push_worker_retention(function_name: str, policy: dict) -> None:
    """Set the Worker's ``VERSION_RETENTION`` to ``policy`` (other env vars untouched)."""
    import json  # noqa: PLC0415

    client = boto3.client("lambda")
    config = client.get_function_configuration(FunctionName=function_name)
    env = dict((config.get("Environment") or {}).get("Variables") or {})
    env["VERSION_RETENTION"] = json.dumps(policy, default=str)
    client.update_function_configuration(FunctionName=function_name, Environment={"Variables": env})


def _release_connector_sync_lock(
    tenant_id: str,
    connector_id: str,
    status_message: str,
) -> None:
    """Release the sync lock on a connector, resetting status to active."""
    if not CONNECTORS_TABLE:
        return
    try:
        table = dynamodb.Table(CONNECTORS_TABLE)
        pk = f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"
        table.update_item(
            Key={"PK": pk, "SK": "INFO"},
            UpdateExpression=(
                "SET active_sync_job_id = :none, #s = :active, updated_at = :now, "
                "status_message = :msg"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":none": "NONE",
                ":active": "active",
                ":now": datetime.now(UTC).isoformat(),
                ":msg": status_message,
            },
            # Never recreate a connector row that a delete or a tenant erasure removed.
            ConditionExpression="attribute_exists(PK)",
        )
    except Exception as lock_err:
        if getattr(lock_err, "response", {}).get("Error", {}).get("Code") == (
            "ConditionalCheckFailedException"
        ):
            return
        logger.error(
            "Failed to release sync lock",
            extra={"connector_id": connector_id, "error": str(lock_err)},
        )


def _mark_sync_history_completed(tenant_id: str, connector_id: str, sync_id: str) -> None:
    """Close the connector-table ``SYNC#`` history row as ``completed`` (empty scope).

    Used only for the zero-object fast path — a normal run's history row is closed by
    the completion monitor when the batch job finishes.
    """
    if not CONNECTORS_TABLE or not connector_id or not tenant_id or not sync_id:
        return
    try:
        table = dynamodb.Table(CONNECTORS_TABLE)
        pk = f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"
        resp = table.query(
            KeyConditionExpression=(Key("PK").eq(pk) & Key("SK").begins_with("SYNC#")),
            ScanIndexForward=False,
            Limit=50,
        )
        now = datetime.now(UTC).isoformat()
        for row in resp.get("Items", []):
            if row.get("sync_id") != sync_id:
                continue
            table.update_item(
                Key={"PK": pk, "SK": row["SK"]},
                UpdateExpression="SET #s = :done, completed_at = :now",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":done": "completed", ":now": now},
            )
            return
    except Exception as hist_err:
        logger.error(
            "Failed to mark sync history completed",
            extra={"connector_id": connector_id, "sync_id": sync_id, "error": str(hist_err)},
        )


def _mark_sync_history_failed(tenant_id: str, connector_id: str, sync_id: str) -> None:
    """Close the connector-table ``SYNC#`` history row as ``failed``.

    The ``SYNC#`` row is created by the API at trigger time and is a *separate*
    record from the ``JOB#`` row this engine updates. An early engine failure
    (no ingestion queue, or an exception before the batch job starts) never
    reaches the completion monitor — it only scans ``processing``/``discovering``
    jobs — so the history row must be closed out here or it stays stuck at
    ``running``. The row is located by ``sync_id`` because its ``SK`` embeds the
    start timestamp, not the id.
    """
    if not CONNECTORS_TABLE or not connector_id or not tenant_id or not sync_id:
        return
    try:
        table = dynamodb.Table(CONNECTORS_TABLE)
        pk = f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"
        resp = table.query(
            KeyConditionExpression=(Key("PK").eq(pk) & Key("SK").begins_with("SYNC#")),
            ScanIndexForward=False,
            Limit=50,
        )
        now = datetime.now(UTC).isoformat()
        for row in resp.get("Items", []):
            if row.get("sync_id") != sync_id:
                continue
            table.update_item(
                Key={"PK": pk, "SK": row["SK"]},
                UpdateExpression="SET #s = :failed, completed_at = :now",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":failed": "failed", ":now": now},
            )
            return
    except Exception as hist_err:
        logger.error(
            "Failed to mark sync history failed",
            extra={"connector_id": connector_id, "sync_id": sync_id, "error": str(hist_err)},
        )


# =============================================================================
# Object Enumeration → Batch-Operations Manifest
# =============================================================================

# Bounded LIST enumeration cap. A first S3 Inventory report is delivered up to 48h after
# configuration, so a fresh manual sync can NEVER block on it inside one Lambda run (the
# previous per-job inventory config + 15-min poll could not succeed by construction). A
# single bounded, paginated enumeration per manual sync is the working alternative; the
# fan-out still runs through S3 Batch Operations (the scale mechanism). Buckets beyond
# the cap need a customer-maintained S3 Inventory (future optimization) — the sync fails
# with an explicit message rather than a partial reconcile.
LIST_ENUMERATION_MAX_OBJECTS = int(os.environ.get("SYNC_LIST_MAX_OBJECTS", "250000"))

#: Object keys per chunk file. S3 Batch Operations invokes the processor once per
#: manifest row, so a manifest of one row per object made a 5,088-object sync cost
#: 5,088 Lambda calls (498 cold starts, 698 throttles on dev). Each row now names a
#: chunk file of this many keys, and one processor call handles the chunk.
SYNC_CHUNK_SIZE = max(1, int(os.environ.get("SYNC_CHUNK_SIZE", "100")))

#: Parallel PutObject calls when writing chunk files.
_CHUNK_WRITE_WORKERS = 16

#: How a sync hands objects to S3 Batch Operations.
#:
#: ``generated`` (default): Batch builds the object list itself (``ManifestGenerator``)
#: and calls the processor once per object. The engine never lists the bucket, so no
#: enumeration cap or Lambda timeout bounds the sync; the processor's reserved
#: concurrency caps how many objects run at once, and Batch retries and reports them.
#:
#: ``chunks``: the engine lists the bucket (bounded by ``SYNC_LIST_MAX_OBJECTS``) into
#: chunk files of ``SYNC_CHUNK_SIZE`` keys, and Batch calls the processor once per
#: chunk. Fewer, longer calls; kept to compare the two.
SYNC_MANIFEST_MODE = os.environ.get("SYNC_MANIFEST_MODE", "generated")


#: S3 Batch's ``MatchAnyPrefix`` list is kept short; a filter that needs more prefixes
#: than this lists under the connector prefix alone (the processor filters the rest).
_MAX_SCAN_PREFIXES = 10

#: ``UserArguments`` has little room; a longer filter is not forwarded (the Worker still
#: applies it, only the sync's skipped count is then less exact).
_MAX_FILTER_ARG_CHARS = 1000


def _scan_prefixes(prefix: str | None, prefix_filter: dict[str, Any] | None) -> list[str]:
    """Key prefixes S3 Batch must list: where the connector's ``include`` patterns can match.

    Each ``include`` pattern lists from its literal head (the text before its first
    ``*``, ``?`` or ``[``), kept inside the connector ``prefix``. ``exclude`` patterns
    never narrow a listing. Anything that cannot narrow safely (no include, a pattern
    with no literal head, too many prefixes, none inside ``prefix``) lists the
    connector ``prefix`` as before; the processor's filter is the exact check.
    """
    base = prefix or ""
    wanted: list[str] = []
    for pattern in (prefix_filter or {}).get("include") or []:
        if not isinstance(pattern, str) or not pattern.strip():
            continue
        head = pattern
        for i, ch in enumerate(pattern):
            if ch in "*?[":
                head = pattern[:i]
                break
        if not head:
            return [base] if base else []
        if head.startswith(base):
            scoped = head
        elif base.startswith(head):
            scoped = base
        else:
            continue  # outside the connector prefix: matches nothing there
        if scoped not in wanted:
            wanted.append(scoped)
    if not wanted or len(wanted) > _MAX_SCAN_PREFIXES:
        return [base] if base else []
    return wanted


def _filter_user_argument(prefix_filter: dict[str, Any] | None) -> dict[str, str]:
    text = _filter_argument(prefix_filter)
    return {"prefixFilter": text} if text else {}


def _filter_argument(prefix_filter: dict[str, Any] | None) -> str:
    """The connector's filter as a compact JSON string for Batch ``UserArguments``."""
    if not prefix_filter or not any(prefix_filter.get(k) for k in ("include", "exclude")):
        return ""
    import json  # noqa: PLC0415

    text = json.dumps(
        {k: prefix_filter.get(k) or [] for k in ("include", "exclude")},
        separators=(",", ":"),
    )
    return text if len(text) <= _MAX_FILTER_ARG_CHARS else ""


@tracer.capture_method
def _generate_list_manifest(
    bucket_name: str,
    prefix: str | None,
    job_id: str,
    connector_id: str,
    prefix_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Enumerate the bucket (bounded, paginated) into chunk files and a manifest of chunks.

    Keys are written :data:`SYNC_CHUNK_SIZE` per chunk file, one object per line as
    ``<URL-encoded key>\t<version id>``, at ``connector-sync/sync-manifests/{connector}/{job}/chunks/
    NNNNNN.txt``. The version id is the object's CURRENT S3 version ("null" in an
    unversioned bucket). The S3 Batch Operations CSV manifest
    (``S3BatchOperations_CSV_20180820``) then has one ``Bucket,Key`` row per chunk,
    naming the chunk file on the reports bucket, so S3 Batch invokes the
    processor once per chunk instead of once per object.

    Returns ``{key, etag, count, chunks, chunk_size}``. ``count == 0`` means an empty
    scope (the caller completes the job immediately; S3 Batch rejects an empty manifest).

    KEYS ARE URL-ENCODED, and must be. A raw key containing a newline would split one
    object across two lines of a chunk file (and a tab would split the key from its
    version id); in the old one-row-per-object manifest a comma or a newline made S3
    Batch reject the WHOLE manifest with ``InvalidManifestContent`` (a bucket of
    5,088 objects had none processed because of ``file,comma.txt.png`` and a key
    with an embedded newline). ``safe="/"`` keeps
    path separators readable, so an ordinary key is unchanged and only genuinely
    special characters are escaped. The processor decodes with ``unquote``, the exact
    inverse of ``quote``.

    Raises:
        RuntimeError: If the infrastructure bucket is unset or the bucket exceeds the
            enumeration cap.
    """
    if not REPORTS_BUCKET:
        raise RuntimeError("REPORTS_BUCKET not configured")

    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import quote

    keys: list[str] = []
    # ListObjectVersions, not ListObjectsV2: every line names the CURRENT version id, so
    # the processor can tell an object the catalog already holds at this version from
    # one that changed while events were missed. An
    # unversioned bucket reports version id "null", which S3 accepts as a version. A key
    # whose latest version is a delete marker is skipped: there is nothing current.
    # Noncurrent versions are not lines: history import reads them per key in the
    # processor, so they are recorded behind the current one.
    paginator = s3_client.get_paginator("list_object_versions")
    page_kwargs: dict[str, Any] = {"Bucket": bucket_name}
    if prefix:
        page_kwargs["Prefix"] = prefix
    for page in paginator.paginate(**page_kwargs):
        for obj in page.get("Versions", []):
            key = obj.get("Key", "")
            if not obj.get("IsLatest") or not key or key.endswith("/"):
                continue
            if not matches_prefix_filter(key, prefix_filter):
                continue
            keys.append(f"{quote(key, safe='/')}\t{obj.get('VersionId') or 'null'}")
            if len(keys) > LIST_ENUMERATION_MAX_OBJECTS:
                raise RuntimeError(
                    f"Bucket exceeds the sync enumeration cap "
                    f"({LIST_ENUMERATION_MAX_OBJECTS} objects); large-bucket sync "
                    "requires an S3 Inventory-based manifest"
                )

    count = len(keys)
    if count == 0:
        return {"key": "", "etag": "", "count": 0, "chunks": 0, "chunk_size": SYNC_CHUNK_SIZE}

    base = manifest_base(connector_id, job_id)
    chunks = [
        (f"{base}/chunks/{n:06d}.txt", keys[i : i + SYNC_CHUNK_SIZE])
        for n, i in enumerate(range(0, count, SYNC_CHUNK_SIZE))
    ]

    def _put_chunk(item: tuple[str, list[str]]) -> None:
        chunk_key, chunk_keys = item
        s3_client.put_object(
            Bucket=REPORTS_BUCKET,
            Key=chunk_key,
            Body=("\n".join(chunk_keys) + "\n").encode("utf-8"),
            ContentType="text/plain",
        )

    # Every chunk must exist before the batch job can read it; list() re-raises the
    # first failure.
    with ThreadPoolExecutor(max_workers=min(_CHUNK_WRITE_WORKERS, len(chunks))) as pool:
        list(pool.map(_put_chunk, chunks))

    manifest_key = f"{base}/manifest.csv"
    manifest_body = "".join(f"{REPORTS_BUCKET},{chunk_key}\n" for chunk_key, _ in chunks)
    put = s3_client.put_object(
        Bucket=REPORTS_BUCKET,
        Key=manifest_key,
        Body=manifest_body.encode("utf-8"),
        ContentType="text/csv",
    )
    logger.info(
        "Sync manifest written",
        extra={"manifest_key": manifest_key, "objects": count, "chunks": len(chunks)},
    )
    return {
        "key": manifest_key,
        "etag": put["ETag"].strip('"'),
        "count": count,
        "chunks": len(chunks),
        "chunk_size": SYNC_CHUNK_SIZE,
    }


# =============================================================================
# S3 Batch Operations
# =============================================================================


@tracer.capture_method
def _create_batch_job(
    manifest: dict[str, Any],
    bucket_name: str,
    connector_id: str,
    tenant_id: str,
    job_id: str,
    target_queue_url: str,
    import_history: bool = False,
    max_versions: int = 0,
    prefix_filter: dict[str, Any] | None = None,
) -> str:
    """Create an S3 Batch Operations job from the LIST-built CSV manifest.

    The batch job invokes the Processor Lambda once per manifest row; each row names a
    chunk file of object keys (``manifestMode: chunks``). The processor reads the
    chunk, compares each object against existing assets (by-location) and relays
    new/modified objects to the sync relay queue. Checksums are NOT enumerated here — the Worker resolves each
    object's CRC64NVME natively via GetObjectAttributes, falling back to the async
    streaming compute worker (awscrt crc64nvme) when S3 has no native digest.

    Args:
        manifest: ``{key, etag, count, chunks, chunk_size}`` from
            :func:`_generate_list_manifest`.

    Returns:
        S3 Batch Operations job ID.

    Raises:
        RuntimeError: If batch job creation fails.
    """
    if not ACCOUNT_ID:
        raise RuntimeError("ACCOUNT_ID not configured")
    if not BATCH_ROLE_ARN:
        raise RuntimeError("BATCH_ROLE_ARN not configured")
    if not PROCESSOR_LAMBDA_ARN:
        raise RuntimeError("PROCESSOR_LAMBDA_ARN not configured")

    try:
        response = s3control.create_job(
            AccountId=ACCOUNT_ID,
            ConfirmationRequired=False,
            Operation={
                "LambdaInvoke": {
                    "FunctionArn": PROCESSOR_LAMBDA_ARN,
                    # UserArguments are only delivered to the Lambda with schema 2.0
                    # (the 1.0 payload has no job.userArguments member).
                    "InvocationSchemaVersion": "2.0",
                    "UserArguments": {
                        "connectorId": connector_id,
                        "tenantId": tenant_id,
                        "syncJobId": job_id,
                        "bucketName": bucket_name,
                        "targetQueueUrl": target_queue_url,
                        "manifestMode": "chunks",
                        # History import (opt-in):
                        # older S3 versions of each NEW object are recorded behind it,
                        # up to the connector's retention.
                        "importHistory": "true" if import_history else "false",
                        "maxVersions": str(max_versions),
                        **_filter_user_argument(prefix_filter),
                    },
                }
            },
            Report={
                "Bucket": f"arn:aws:s3:::{REPORTS_BUCKET}",
                "Prefix": report_prefix(connector_id, job_id),
                "Format": "Report_CSV_20180820",
                "Enabled": True,
                "ReportScope": "FailedTasksOnly",
            },
            Manifest={
                "Spec": {
                    "Format": "S3BatchOperations_CSV_20180820",
                    # Each row names a CHUNK FILE on the reports bucket; the
                    # objects' version ids are inside it, one per line.
                    "Fields": ["Bucket", "Key"],
                },
                "Location": {
                    "ObjectArn": f"arn:aws:s3:::{REPORTS_BUCKET}/{manifest['key']}",
                    "ETag": manifest["etag"],
                },
            },
            Priority=10,
            RoleArn=BATCH_ROLE_ARN,
            Tags=[
                {"Key": "ConnectorId", "Value": connector_id},
                {"Key": "SyncJobId", "Value": job_id},
                {"Key": "ManagedBy", "Value": "medialake-connector-service"},
            ],
            Description=f"Sync job {job_id} for connector {connector_id}",
        )
        batch_job_id = response["JobId"]
        logger.info(
            "S3 Batch Operations job created",
            extra={"batch_job_id": batch_job_id, "sync_job_id": job_id},
        )
        return batch_job_id

    except Exception as e:
        raise RuntimeError(f"Failed to create S3 Batch job: {e}") from e


@tracer.capture_method
def _create_generated_batch_job(
    bucket_name: str,
    prefix: str | None,
    connector_id: str,
    tenant_id: str,
    job_id: str,
    target_queue_url: str,
    function_arn: str,
    import_history: bool = False,
    max_versions: int = 0,
    prefix_filter: dict[str, Any] | None = None,
) -> str:
    """Create an S3 Batch Operations job that generates its own manifest.

    Batch lists ``bucket_name`` (under ``prefix``, narrowed to the connector's
    ``include`` patterns, see :func:`_scan_prefixes`) itself and invokes
    ``function_arn`` (this sync's intake function) once per object. The generated list is written next to the job's other artifacts
    (``EnableManifestOutput``) in S3 Inventory format, as the record of exactly what
    the sync covered. No size filter: it would drop real zero-byte files; folder
    placeholders are skipped by the processor instead.

    A scope that matches nothing makes Batch FAIL the job (``InvalidManifestContent``,
    "Manifest generation found no keys"); the completion monitor treats that as an
    empty, completed sync.

    Returns:
        S3 Batch Operations job ID.
    """
    if not ACCOUNT_ID:
        raise RuntimeError("ACCOUNT_ID not configured")
    if not BATCH_ROLE_ARN:
        raise RuntimeError("BATCH_ROLE_ARN not configured")
    if not REPORTS_BUCKET:
        raise RuntimeError("REPORTS_BUCKET not configured")

    generator: dict[str, Any] = {
        "SourceBucket": f"arn:aws:s3:::{bucket_name}",
        "EnableManifestOutput": True,
        "ManifestOutputLocation": {
            "Bucket": f"arn:aws:s3:::{REPORTS_BUCKET}",
            "ManifestPrefix": f"{manifest_base(connector_id, job_id)}/generated",
            "ManifestFormat": "S3InventoryReport_CSV_20211130",
            "ManifestEncryption": {"SSES3": {}},
        },
    }
    prefixes = _scan_prefixes(prefix, prefix_filter)
    if prefixes:
        generator["Filter"] = {"KeyNameConstraint": {"MatchAnyPrefix": prefixes}}

    try:
        response = s3control.create_job(
            AccountId=ACCOUNT_ID,
            ConfirmationRequired=False,
            Operation={
                "LambdaInvoke": {
                    "FunctionArn": function_arn,
                    "InvocationSchemaVersion": "2.0",
                    "UserArguments": {
                        "connectorId": connector_id,
                        "tenantId": tenant_id,
                        "syncJobId": job_id,
                        "bucketName": bucket_name,
                        "targetQueueUrl": target_queue_url,
                        "manifestMode": "generated",
                        # On a versioned bucket the generated manifest names each
                        # object's CURRENT version; the intake forwards it with these.
                        "importHistory": "true" if import_history else "false",
                        "maxVersions": str(max_versions),
                        **_filter_user_argument(prefix_filter),
                    },
                }
            },
            Report={
                "Bucket": f"arn:aws:s3:::{REPORTS_BUCKET}",
                "Prefix": report_prefix(connector_id, job_id),
                "Format": "Report_CSV_20180820",
                "Enabled": True,
                "ReportScope": "FailedTasksOnly",
            },
            ManifestGenerator={"S3JobManifestGenerator": generator},
            Priority=10,
            RoleArn=BATCH_ROLE_ARN,
            ClientRequestToken=job_id,
            Tags=[
                {"Key": "ConnectorId", "Value": connector_id},
                {"Key": "SyncJobId", "Value": job_id},
                {"Key": "ManagedBy", "Value": "medialake-connector-service"},
            ],
            Description=f"Sync job {job_id} for connector {connector_id}",
        )
    except Exception as e:
        raise RuntimeError(f"Failed to create S3 Batch job: {e}") from e
    batch_job_id = response["JobId"]
    logger.info(
        "S3 Batch Operations job created (generated manifest)",
        extra={"batch_job_id": batch_job_id, "sync_job_id": job_id},
    )
    return batch_job_id


# =============================================================================
# Handler
# =============================================================================


# Event logging is opt-in (POWERTOOLS_LOGGER_LOG_EVENT), as for every worker.
@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Sync Engine handler — enumerates the scope and submits the S3 Batch Operations job."""
    job_id = event.get("jobId", str(uuid.uuid4()))
    connector_id = event.get("connectorId", "")
    tenant_id = event.get("tenantId", "")
    bucket_name = event.get("bucketName", "")

    if not connector_id or not bucket_name:
        logger.error("Missing required fields", extra={"event_keys": sorted(event)})
        return {"status": "error", "reason": "missing_fields"}

    logger.info(
        "Sync engine started",
        extra={
            "job_id": job_id,
            "connector_id": connector_id,
            "bucket_name": bucket_name,
        },
    )
    tracer.put_annotation("job_id", job_id)
    tracer.put_annotation("connector_id", connector_id)

    repo = SyncJobRepository(SYNC_JOB_TABLE)

    # Create job record
    repo.create_job(job_id, connector_id, tenant_id, bucket_name)
    repo.update_status(job_id, "discovering", status_message="Enumerating bucket objects")

    # The connector's prefix (its declared ``config``) and its queue URL
    connector = _get_connector(connector_id, tenant_id)
    config = (connector or {}).get("config") or {}
    prefix = config.get("prefix") or None
    prefix_filter = config.get("prefixFilter") or None
    target_queue_url = connector.get("sqs_queue_url", "") if connector else ""
    # Platform-owned, beside the declared settings (asset versions).
    import_history = bool((connector or {}).get("import_history"))
    effective_retention = _refresh_retention_for_sync(connector)
    max_versions = int(
        effective_retention.get("max_versions") or os.environ.get("ASSET_VERSIONS_DEFAULT_MAX", 10)
    )

    if not target_queue_url:
        logger.error(
            "Connector has no ingestion queue URL",
            extra={"connector_id": connector_id},
        )
        repo.update_status(job_id, "failed", status_message="No ingestion queue URL configured")
        _release_connector_sync_lock(tenant_id, connector_id, "Sync failed: no ingestion queue URL")
        _mark_sync_history_failed(tenant_id, connector_id, job_id)
        return {"status": "failed", "jobId": job_id, "error": "no_queue_url"}

    try:
        if SYNC_MANIFEST_MODE == "generated":
            intake_name, intake_arn = _provision_intake(job_id, connector_id, tenant_id)
            if not _sync_wanted(job_id, connector_id, tenant_id):
                return _stop_unwanted_sync(job_id, intake_name)
            try:
                batch_job_id = _create_generated_batch_job(
                    bucket_name=bucket_name,
                    prefix=prefix,
                    connector_id=connector_id,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    target_queue_url=target_queue_url,
                    function_arn=intake_arn,
                    import_history=import_history,
                    max_versions=max_versions,
                    prefix_filter=prefix_filter,
                )
            except Exception:
                # No job will ever call it: give the reservation back now.
                sync_intake.delete(lambda_client, intake_name)
                raise
            try:
                repo.update_status(
                    job_id,
                    "processing",
                    status_message=f"S3 Batch job {batch_job_id} is listing and queueing objects",
                    metadata={
                        "batch_job_id": batch_job_id,
                        "manifest_mode": "generated",
                        "intake_function": intake_name,
                    },
                    require_live=True,
                )
            except ClientError as err:
                if err.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    # The batch job runs but the job row does not name its function: undo.
                    _stop_unwanted_sync(job_id, intake_name, batch_job_id)
                    raise
                # Erased or cancelled while the batch job was being created.
                return _stop_unwanted_sync(job_id, intake_name, batch_job_id)
            logger.info(
                "Sync engine complete — batch job submitted (generated manifest)",
                extra={"job_id": job_id, "batch_job_id": batch_job_id},
            )
            return {"status": "processing", "jobId": job_id, "batchJobId": batch_job_id}

        # Enumerate the bucket scope into a Batch Operations CSV manifest
        # (bounded LIST — see _generate_list_manifest; checksums resolve per object in
        # the Worker via GetObjectAttributes → async awscrt streaming compute).
        manifest = _generate_list_manifest(bucket_name, prefix, job_id, connector_id, prefix_filter)
        total_objects = manifest["count"]

        # Empty scope: nothing to reconcile. S3 Batch rejects an empty manifest, so
        # complete the job immediately (release the lock + close the history row).
        if total_objects == 0:
            zero_stats = {
                "total_objects_scanned": 0,
                "total_objects_to_process": 0,
                "total_objects_processed": 0,
                "objects_created": 0,
                "objects_updated": 0,
                "errors": 0,
            }
            repo.update_status(
                job_id,
                "completed",
                status_message="No objects in scope — nothing to reconcile",
                stats=zero_stats,
            )
            _release_connector_sync_lock(tenant_id, connector_id, "Sync complete: empty scope")
            _mark_sync_history_completed(tenant_id, connector_id, job_id)
            logger.info("Sync scope empty — completed immediately", extra={"job_id": job_id})
            return {"status": "completed", "jobId": job_id, "totalObjectsScanned": 0}

        repo.update_status(
            job_id,
            "discovering",
            status_message=f"Enumeration complete: {total_objects} objects found",
            stats={
                "total_objects_scanned": total_objects,
                "total_objects_to_process": total_objects,
                "total_objects_processed": 0,
                "objects_created": 0,
                "objects_updated": 0,
                "errors": 0,
            },
            metadata={"manifest_key": manifest["key"]},
        )

        # Create the S3 Batch Operations job over the manifest
        batch_job_id = _create_batch_job(
            manifest=manifest,
            bucket_name=bucket_name,
            connector_id=connector_id,
            tenant_id=tenant_id,
            job_id=job_id,
            target_queue_url=target_queue_url,
            import_history=import_history,
            max_versions=max_versions,
            prefix_filter=prefix_filter,
        )

        repo.update_status(
            job_id,
            "processing",
            status_message=(
                f"S3 Batch job {batch_job_id} processing {total_objects} objects "
                f"in {manifest['chunks']} chunks"
            ),
            metadata={
                "manifest_key": manifest["key"],
                "batch_job_id": batch_job_id,
                # The completion monitor turns chunk-level Batch results back into
                # object counts with these.
                "manifest_mode": "chunks",
                "chunk_size": manifest["chunk_size"],
                "chunk_count": manifest["chunks"],
            },
        )

        metrics.add_metric(name="SyncObjectsDiscovered", unit=MetricUnit.Count, value=total_objects)

        logger.info(
            "Sync engine complete — batch job submitted",
            extra={
                "job_id": job_id,
                "batch_job_id": batch_job_id,
                "total_objects": total_objects,
            },
        )

        return {
            "status": "processing",
            "jobId": job_id,
            "batchJobId": batch_job_id,
            "totalObjectsScanned": total_objects,
        }

    except Exception as e:
        logger.exception("Sync engine failed")
        try:
            repo.update_status(job_id, "failed", status_message=str(e), require_live=True)
        except ClientError as err:
            if err.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            # The row is gone or cancelled (an erasure): do not write a stub row back.
        _release_connector_sync_lock(tenant_id, connector_id, f"Sync failed: {e!s}")
        _mark_sync_history_failed(tenant_id, connector_id, job_id)
        return {"status": "failed", "jobId": job_id, "error": str(e)}
