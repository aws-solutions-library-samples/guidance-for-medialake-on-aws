"""Sync Completion Monitor — detects when sync jobs finish.

Triggered by EventBridge schedule (every 60s) to check active sync jobs.
Checks S3 Batch Operations job status and marks sync jobs as completed
when the batch job finishes.

"""

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr, Key
from infra import sync_intake

# Canonical connector key builders (shared with the API repository via the
# domain-connectors layer). Dual-context import: bare `domain` at Lambda runtime,
# package path under tests.
try:  # pragma: no cover - runtime path
    from domain.keys import connector_pk, status_gsi2pk
    from domain.sync_engine import WORKER, WORKER_SYNC_STALE_AFTER
except ImportError:  # pragma: no cover - test path
    from connectors.domain.keys import connector_pk, status_gsi2pk
    from connectors.domain.sync_engine import WORKER, WORKER_SYNC_STALE_AFTER

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")
CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
ACCOUNT_ID = os.environ.get("ACCOUNT_ID", "")

dynamodb = boto3.resource("dynamodb")
s3control = boto3.client("s3control")
lambda_client = boto3.client("lambda")

#: Only functions under this prefix are ever deleted here.
INTAKE_PREFIX = sync_intake.function_name_prefix(
    os.environ.get("RESOURCE_PREFIX", ""), os.environ.get("ENVIRONMENT", "")
)
#: How long a failed sync keeps its intake function (and its reservation) for a retry.
FAILED_SYNC_RETENTION_DAYS = int(os.environ.get("SYNC_FAILED_RETENTION_DAYS", "7"))


def _release_intake(table: Any, job: dict[str, Any]) -> None:
    """Delete the sync's intake function, giving its reservation back.

    Called once Batch has finished calling it (Complete or an empty scope). Best
    effort: a failure is logged and the expiry sweep deletes it later.
    """
    name = (job.get("metadata") or {}).get("intake_function")
    if not name:
        return
    try:
        sync_intake.delete(lambda_client, name, prefix=INTAKE_PREFIX)
        table.update_item(
            Key={"PK": f"JOB#{job.get('job_id', '')}", "SK": "INFO"},
            UpdateExpression="REMOVE metadata.intake_function, metadata.intake_expires_at",
        )
        logger.info("Sync intake function deleted", extra={"function_name": name})
    except Exception as e:  # noqa: BLE001
        # The job leaves "processing" after this call and is not polled again, so
        # without an expiry nothing would retry the delete and the reservation would
        # stay for good. The expiry sweep deletes it.
        logger.warning(
            "Failed to delete sync intake function", extra={"function_name": name, "error": str(e)}
        )
        _keep_intake(table, job, days=0)


def _keep_intake(
    table: Any, job: dict[str, Any], *, days: int = FAILED_SYNC_RETENTION_DAYS
) -> None:
    """A failed sync keeps its intake function for a retry, until the expiry.

    ``days=0`` expires it at once: the next sweep deletes it."""
    if not (job.get("metadata") or {}).get("intake_function"):
        return
    expires = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    try:
        table.update_item(
            Key={"PK": f"JOB#{job.get('job_id', '')}", "SK": "INFO"},
            UpdateExpression="SET metadata.intake_expires_at = :exp",
            ExpressionAttributeValues={":exp": expires},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to record intake expiry", extra={"error": str(e)})


def _sweep_expired_intakes() -> int:
    """Delete intake functions kept by failed syncs whose expiry has passed."""
    if not SYNC_JOB_TABLE:
        return 0
    table = dynamodb.Table(SYNC_JOB_TABLE)
    now = datetime.now(UTC).isoformat()
    swept = 0
    kwargs: dict[str, Any] = {"FilterExpression": Attr("metadata.intake_expires_at").exists()}
    while True:
        resp = table.scan(**kwargs)
        for row in resp.get("Items", []):
            meta = row.get("metadata") or {}
            if str(meta.get("intake_expires_at", "")) > now or not meta.get("intake_function"):
                continue
            try:
                sync_intake.delete(lambda_client, meta["intake_function"], prefix=INTAKE_PREFIX)
                table.update_item(
                    Key={"PK": f"JOB#{row['job_id']}", "SK": "INFO"},
                    UpdateExpression="REMOVE metadata.intake_function, metadata.intake_expires_at",
                )
                swept += 1
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "Failed to sweep intake function",
                    extra={
                        "job_id": row.get("job_id", ""),
                        "function_name": meta["intake_function"],
                        "error": str(e),
                    },
                )
        if not resp.get("LastEvaluatedKey"):
            return swept
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _release_sync_lock(job: dict[str, Any]) -> None:
    """Release the sync lock on a connector after job completion/failure."""
    connector_id = job.get("connector_id", "")
    tenant_id = job.get("tenant_id", "")
    if not CONNECTORS_TABLE or not connector_id or not tenant_id:
        return
    try:
        conn_table = dynamodb.Table(CONNECTORS_TABLE)
        pk = connector_pk(tenant_id, connector_id)
        conn_table.update_item(
            Key={"PK": pk, "SK": "INFO"},
            UpdateExpression=(
                "SET active_sync_job_id = :none, #s = :active, updated_at = :now, "
                "GSI2PK = :gsi2pk REMOVE status_message"
            ),
            # Never recreate a connector row that a delete or a tenant erasure removed.
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":none": "NONE",
                ":active": "active",
                ":now": datetime.now(UTC).isoformat(),
                # Keep the status index in lockstep with the restored status.
                ":gsi2pk": status_gsi2pk(tenant_id, "active"),
            },
        )
    except Exception as e:
        if (
            getattr(e, "response", {}).get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            logger.info(
                "Connector is gone; no sync lock to release", extra={"connector_id": connector_id}
            )
            return
        logger.error(
            "Failed to release sync lock",
            extra={"connector_id": connector_id, "error": str(e)},
        )


def _record_connector_sync(tenant_id: str, connector_id: str, status: str, size: int) -> None:
    """Stamp the connector row with its last sync and add the bytes the sync ingested.

    Called once per sync, when the job reaches a terminal status. Objects a sync
    skipped add no bytes, so repeating a sync does not double ``total_size``.
    Best-effort: a failure is logged and never blocks the completion.
    """
    try:
        dynamodb.Table(CONNECTORS_TABLE).update_item(
            Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
            UpdateExpression=(
                "SET last_sync_at = :now, last_sync_status = :status, "
                "total_size = if_not_exists(total_size, :zero) + :size"
            ),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={
                ":now": datetime.now(UTC).isoformat(),
                ":status": status,
                ":size": size,
                ":zero": 0,
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "Failed to record last sync on connector",
            extra={"connector_id": connector_id, "error": str(e)},
        )


def _update_sync_history(
    tenant_id: str,
    connector_id: str,
    sync_id: str,
    status: str,
    job_stats: dict[str, Any] | None,
) -> None:
    """Reconcile the connector-table ``SYNC#`` history row to a terminal status.

    The ``SYNC#`` row is created by the API at trigger time (status ``running``,
    zero stats) and is a *separate* record from the ``JOB#`` row the workers
    update. Without this reconciliation, sync history stays stuck at ``running``
    with zero stats even after the underlying job finishes. The row is located
    by ``sync_id`` because its ``SK`` embeds the start timestamp, not the id.
    """
    if not CONNECTORS_TABLE or not connector_id or not tenant_id or not sync_id:
        return
    job_stats = job_stats or {}
    # Map the JOB# stats shape onto the SYNC# stats shape. objects_deleted is not
    # tracked by the sync job, so it remains 0.
    sync_stats = {
        "objects_processed": job_stats.get("total_objects_processed", 0),
        "objects_created": job_stats.get("objects_created", 0),
        "objects_updated": job_stats.get("objects_updated", 0),
        "objects_skipped": job_stats.get("objects_skipped", 0),
        "objects_deleted": 0,
        "bytes_processed": int(job_stats.get("bytes_processed", 0) or 0),
        "errors": job_stats.get("errors", 0),
        # History import; present only when the job counted them.
        **{
            name: job_stats[name]
            for name in ("versions_imported", "versions_skipped", "versions_beyond_retention")
            if name in job_stats
        },
    }
    _record_connector_sync(tenant_id, connector_id, status, sync_stats["bytes_processed"])
    try:
        conn_table = dynamodb.Table(CONNECTORS_TABLE)
        pk = connector_pk(tenant_id, connector_id)
        resp = conn_table.query(
            KeyConditionExpression=(Key("PK").eq(pk) & Key("SK").begins_with("SYNC#")),
            ScanIndexForward=False,
            Limit=50,
        )
        now = datetime.now(UTC).isoformat()
        for row in resp.get("Items", []):
            if row.get("sync_id") != sync_id:
                continue
            conn_table.update_item(
                Key={"PK": pk, "SK": row["SK"]},
                UpdateExpression="SET #s = :status, completed_at = :now, stats = :stats",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":status": status,
                    ":now": now,
                    ":stats": sync_stats,
                },
            )
            return
        logger.warning(
            "No SYNC# history row found to reconcile",
            extra={"connector_id": connector_id, "sync_id": sync_id},
        )
    except Exception as e:
        logger.error(
            "Failed to update sync history",
            extra={"connector_id": connector_id, "sync_id": sync_id, "error": str(e)},
        )


@tracer.capture_method
def _check_active_jobs() -> list[dict[str, Any]]:
    """Find all active sync jobs (status = processing or discovering).

    Paginates the scan because DynamoDB ``Limit`` caps items *evaluated*,
    not items *returned* after the filter.  Without pagination a table
    with many completed jobs could return zero results even when active
    jobs exist.
    """
    if not SYNC_JOB_TABLE:
        return []

    table = dynamodb.Table(SYNC_JOB_TABLE)
    results: list[dict[str, Any]] = []
    max_results = 100  # Safety cap

    for status in ("processing", "discovering"):
        try:
            scan_kwargs: dict[str, Any] = {
                "FilterExpression": "#s = :status",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": {":status": status},
            }
            while True:
                resp = table.scan(**scan_kwargs)
                results.extend(resp.get("Items", []))
                if len(results) >= max_results:
                    break
                last_key = resp.get("LastEvaluatedKey")
                if not last_key:
                    break
                scan_kwargs["ExclusiveStartKey"] = last_key
        except Exception as e:
            logger.warning(
                "Failed to scan for active jobs",
                extra={"status": status, "error": str(e)},
            )

    return results[:max_results]


def _report_location_from_desc(job_desc: dict[str, Any]) -> str | None:
    """Build the ``s3://bucket/prefix`` completion-report location from a describe_job Report.

    S3 returns the report bucket as an ARN (``arn:aws:s3:::name``); normalize it to an
    ``s3://`` URI so the UI can offer a download link. Returns ``None`` when reporting is
    disabled or unset.
    """
    report = job_desc.get("Report", {})
    if not report or not report.get("Enabled", True):
        return None
    bucket = (report.get("Bucket") or "").replace("arn:aws:s3:::", "")
    prefix = report.get("Prefix") or ""
    if not bucket:
        return None
    return f"s3://{bucket}/{prefix}".rstrip("/")


def _persist_batch_monitoring(
    table: Any,
    job_id: str,
    batch_status: str,
    progress: dict[str, Any],
    job_desc: dict[str, Any],
    manifest_mode: str | None = None,
) -> None:
    """Persist live S3 Batch status + task counts + completion-report onto the ``JOB#`` row.

    Best-effort: keeps the monitoring card current for the API read. Never raises
    — a persistence hiccup must not stop the completion sweep from finishing real jobs.

    In chunk mode a Batch task is a chunk of objects, so its counts go to
    ``stats.chunks_*``. The API's ``taskCounts`` then fall back to the per-object
    processed and error counts, instead of showing 51 "tasks" for 5,088 objects.
    """
    succeeded = int(progress.get("NumberOfTasksSucceeded", 0) or 0)
    failed = int(progress.get("NumberOfTasksFailed", 0) or 0)
    total = int(progress.get("TotalNumberOfTasks", 0) or 0)
    report_location = _report_location_from_desc(job_desc)

    chunked = manifest_mode == "chunks"
    ok_field, ko_field, total_field = (
        ("chunks_succeeded", "chunks_failed", "total_chunks")
        if chunked
        else ("tasks_succeeded", "tasks_failed", "total_batch_tasks")
    )
    set_parts = [
        "metadata.batch_status = :bs",
        f"stats.{ok_field} = :ok",
        f"stats.{ko_field} = :ko",
        "last_updated = :now",
    ]
    expr_values: dict[str, Any] = {
        ":bs": batch_status,
        ":ok": succeeded,
        ":ko": failed,
        ":now": datetime.now(UTC).isoformat(),
    }
    if total > 0:
        set_parts.append(f"stats.{total_field} = :total")
        expr_values[":total"] = total
    if report_location:
        set_parts.append("metadata.completion_report = :report")
        expr_values[":report"] = report_location

    try:
        table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeValues=expr_values,
        )
    except Exception as e:  # noqa: BLE001 — monitoring persistence is best-effort
        logger.warning(
            "Failed to persist batch monitoring fields",
            extra={"job_id": job_id, "error": str(e)},
        )


#: A sync job still "processing" this long after it was created has lost its
#: terminal signal — S3 Batch does not run for a day. Force it to failed and
#: release the connector's lock instead of holding it forever.
MAX_RUNNING_AGE = timedelta(hours=24)


def _terminate_job(table: Any, job: dict[str, Any], *, status: str, message: str) -> None:
    """Move a job to a terminal ``status``, release the sync lock, close history.

    The one place every "the job is over and nothing else will say so" path
    converges: S3 Batch Failed, out-of-band Cancelled, and the max-age watchdog.
    """
    job_id = job.get("job_id", "")
    try:
        table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression="SET #s = :status, status_message = :msg, last_updated = :now",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":status": status,
                ":msg": message,
                ":now": datetime.now(UTC).isoformat(),
            },
            # Only the run that changes the status adds the sync's bytes to the
            # connector total, so a repeat run cannot add them twice.
            ConditionExpression="#s <> :status",
        )
    except Exception as e:
        code = getattr(e, "response", {}).get("Error", {}).get("Code")
        if code == "ConditionalCheckFailedException":
            return  # Already in this terminal status
        raise
    _release_sync_lock(job)
    _update_sync_history(
        job.get("tenant_id", ""),
        job.get("connector_id", ""),
        job_id,
        status,
        job.get("stats", {}),
    )


def _parsed_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _reported_too_long_ago(job: dict[str, Any], *, now: datetime | None = None) -> bool:
    """True when a worker sync's last report is older than :data:`WORKER_SYNC_STALE_AFTER`.

    A worker sync has no S3 Batch job to poll and may run for days on a large tree,
    so it is bounded by silence, not by age. ``last_updated`` moves with every report.
    """
    last = _parsed_time(job.get("last_updated") or job.get("create_time"))
    return last is not None and (now or datetime.now(UTC)) - last > WORKER_SYNC_STALE_AFTER


def _running_too_long(job: dict[str, Any], *, now: datetime | None = None) -> bool:
    """True when the job's ``create_time`` is older than :data:`MAX_RUNNING_AGE`."""
    raw = job.get("create_time") or job.get("created_at")
    if not raw:
        return False
    try:
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - created > MAX_RUNNING_AGE


@tracer.capture_method
def _check_job_completion(job: dict[str, Any]) -> bool:
    """Check if a sync job is complete and update status if so.

    Performs a fresh ``get_item`` to read the latest stats rather than
    relying on the (potentially stale) scan result.  This avoids a race
    where the processor updates stats between the scan and this check.

    Returns True if the job was marked as completed.
    """
    job_id = job.get("job_id", "")
    if not job_id:
        return False

    # Fresh read to avoid stale scan data
    table = dynamodb.Table(SYNC_JOB_TABLE)
    try:
        fresh_resp = table.get_item(Key={"PK": f"JOB#{job_id}", "SK": "INFO"})
        fresh_job = fresh_resp.get("Item")
        if not fresh_job:
            return False
    except Exception as e:
        logger.error("Failed to fetch fresh job data", extra={"job_id": job_id, "error": str(e)})
        return False

    # A worker sync (the connector's own worker walks the remote system) ends by its
    # own report; the monitor only fails one whose reports have stopped.
    if fresh_job.get("engine") == WORKER:
        if not _reported_too_long_ago(fresh_job):
            return False
        hours = int(WORKER_SYNC_STALE_AFTER.total_seconds() // 3600)
        logger.warning(
            "Worker sync stopped reporting; failing it and releasing lock",
            extra={"job_id": job_id, "last_updated": fresh_job.get("last_updated")},
        )
        _terminate_job(
            table,
            fresh_job,
            status="failed",
            message=f"The connector's worker sent no sync report for {hours}h",
        )
        return True

    # Max-age watchdog: ANY missed terminal signal — not only an
    # out-of-band cancellation — would otherwise hold the connector's sync lock
    # forever. Checked before describe_job so a job whose batch id is gone or
    # whose describe call keeps failing is still bounded.
    if _running_too_long(fresh_job):
        logger.warning(
            "Sync job exceeded max running age; forcing failure and releasing lock",
            extra={"job_id": job_id, "create_time": fresh_job.get("create_time")},
        )
        # Nothing will call the intake function again; give the reservation back.
        _release_intake(table, fresh_job)
        _terminate_job(
            table,
            fresh_job,
            status="failed",
            message=f"Sync job exceeded {int(MAX_RUNNING_AGE.total_seconds() // 3600)}h without completing",
        )
        return True

    stats = fresh_job.get("stats", {})
    total_to_process = stats.get("total_objects_to_process", 0)
    total_processed = stats.get("total_objects_processed", 0)
    metadata = fresh_job.get("metadata", {})
    batch_job_id = metadata.get("batch_job_id")

    # Check S3 Batch Operations job status if available
    if batch_job_id and ACCOUNT_ID:
        try:
            batch_resp = s3control.describe_job(AccountId=ACCOUNT_ID, JobId=batch_job_id)
            job_desc = batch_resp.get("Job", {})
            batch_status = job_desc.get("Status", "")
            progress = job_desc.get("ProgressSummary", {})

            # Persist live batch-monitoring fields on EVERY poll so the Sync &
            # Jobs job card reflects real S3 Batch status, succeeded/failed task counts, and
            # the completion-report location without the API having to call describe_job.
            chunked = metadata.get("manifest_mode") == "chunks"
            queued = metadata.get("manifest_mode") == "generated"
            _persist_batch_monitoring(
                table,
                job_id,
                batch_status,
                progress,
                job_desc,
                manifest_mode=metadata.get("manifest_mode"),
            )

            if batch_status == "Complete":
                # Complete is TERMINAL: every task is accounted for (succeeded OR
                # failed). Counting only successes left a run with failed tasks
                # below total_to_process forever — the job never completed and the
                # connector's sync lock never released.
                if queued:
                    # Batch is done calling the intake function: give its
                    # reservation back now, even if the backlog is still draining.
                    _release_intake(table, fresh_job)
                    # Generated mode: Batch only QUEUED each object; the work
                    # queue's consumer and the relay count them as they finish.
                    # Record the total and the tasks Batch could not queue, and
                    # complete once processed + unqueued reaches the total.
                    total_to_process = int(progress.get("TotalNumberOfTasks", 0) or 0)
                    unqueued = int(progress.get("NumberOfTasksFailed", 0) or 0)
                    table.update_item(
                        Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
                        UpdateExpression=(
                            "SET stats.total_objects_to_process = :total, "
                            "stats.unqueued_tasks = :unqueued"
                        ),
                        ExpressionAttributeValues={
                            ":total": total_to_process,
                            ":unqueued": unqueued,
                        },
                    )
                    if total_to_process <= 0:
                        return False
                    if int(total_processed or 0) + unqueued < total_to_process:
                        return False  # Queued objects are still being processed
                    return _mark_completed(table, fresh_job, stats, extra_errors=unqueued)
                if chunked:
                    # Batch counted CHUNKS, so the object total stays the
                    # engine's count. Errors are the processor's per-object errors,
                    # plus every object in a chunk that failed without reaching the
                    # processor's count (a chunk that could not be read): those
                    # objects' outcomes are unknown.
                    failed_chunks = int(progress.get("NumberOfTasksFailed", 0) or 0)
                    counted_chunks = int(stats.get("error_chunks", 0) or 0)
                    chunk_size = int(metadata.get("chunk_size", 0) or 0)
                    unknown = max(failed_chunks - counted_chunks, 0) * chunk_size
                    errors = min(int(stats.get("errors", 0) or 0) + unknown, total_to_process)
                    total_processed = total_to_process
                else:
                    total_to_process = progress.get("TotalNumberOfTasks", total_to_process)
                    succeeded = progress.get("NumberOfTasksSucceeded", 0)
                    errors = progress.get("NumberOfTasksFailed", 0)
                    total_processed = succeeded + errors

                # Update stats from batch job
                table.update_item(
                    Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
                    UpdateExpression=(
                        "SET stats.total_objects_to_process = :total, "
                        "stats.total_objects_processed = :processed, "
                        "stats.#errs = :errors"
                    ),
                    ExpressionAttributeNames={"#errs": "errors"},
                    ExpressionAttributeValues={
                        ":total": total_to_process,
                        ":processed": total_processed,
                        ":errors": errors,
                    },
                )
            elif batch_status == "Failed" and _is_empty_generated_scope(job_desc):
                # Batch fails a generated manifest that matched nothing. For a sync
                # that is an empty scope: complete it, as the engine does for an
                # empty listing.
                logger.info("Sync scope empty (generated manifest)", extra={"job_id": job_id})
                _release_intake(table, fresh_job)
                table.update_item(
                    Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
                    UpdateExpression=(
                        "SET stats.total_objects_to_process = :zero, "
                        "stats.total_objects_processed = :zero, stats.#errs = :zero"
                    ),
                    ExpressionAttributeNames={"#errs": "errors"},
                    ExpressionAttributeValues={":zero": 0},
                )
                return _mark_completed(
                    table, fresh_job, stats, message="No objects in scope — nothing to reconcile"
                )
            elif batch_status == "Failed":
                _keep_intake(table, fresh_job)
                failure_reasons = batch_resp.get("Job", {}).get("FailureReasons", [])
                reason = (
                    failure_reasons[0].get("FailureCode", "Unknown")
                    if failure_reasons
                    else "Unknown"
                )
                _terminate_job(
                    table, fresh_job, status="failed", message=f"S3 Batch job failed: {reason}"
                )
                return True  # Handled (as failure)
            elif batch_status in ("Active", "Preparing", "New", "Cancelling"):
                return False  # Still running (or on its way to a terminal state)
            elif batch_status == "Cancelled":
                _keep_intake(table, fresh_job)
                # Reached only for an OUT-OF-BAND cancellation (console, CLI, AWS):
                # the cancel endpoint already moves the JOB row off processing, so a
                # job that is still "processing" here had nobody release its lock.
                # Treating it as "already handled" left the JOB row running forever,
                # re-polled every cycle, and the connector 409ing "already syncing"
                # on every new sync. Terminal, like Failed.
                _terminate_job(
                    table,
                    fresh_job,
                    status="cancelled",
                    message="S3 Batch job was cancelled outside the sync API",
                )
                return True  # Handled (as cancellation)
        except Exception as e:
            logger.warning(
                "Failed to check batch job status",
                extra={"batch_job_id": batch_job_id, "error": str(e)},
            )

    if total_to_process <= 0:
        return False  # Discovery not complete yet

    if total_processed < total_to_process:
        return False  # Still processing

    # All objects processed — mark as completed
    return _mark_completed(table, fresh_job, stats)


def _is_empty_generated_scope(job_desc: dict[str, Any]) -> bool:
    """True when Batch failed only because its generated manifest matched no keys."""
    for reason in job_desc.get("FailureReasons") or []:
        if reason.get("FailureCode") == "InvalidManifestContent" and "found no keys" in str(
            reason.get("FailureReason", "")
        ):
            return True
    return False


def _mark_completed(
    table: Any,
    fresh_job: dict[str, Any],
    stats: dict[str, Any],
    extra_errors: int = 0,
    *,
    message: str | None = None,
) -> bool:
    """Mark the job completed, release the connector's lock and close its history row.

    ``extra_errors`` are added to the error count in the same conditional write that
    completes the job, so they are added exactly once however often this runs. The
    engine's in-progress message is replaced by ``message``, or removed.
    """
    job_id = fresh_job.get("job_id", "")
    now = datetime.now(UTC).isoformat()
    update = "SET #s = :completed, last_updated = :now, completed_at = :now"
    names = {"#s": "status"}
    values: dict[str, Any] = {":completed": "completed", ":now": now}
    if extra_errors:
        update += ", stats.#errs = if_not_exists(stats.#errs, :zero) + :extra_errors"
        names["#errs"] = "errors"
        values.update({":zero": 0, ":extra_errors": extra_errors})
    if message:
        update += ", status_message = :msg"
        values[":msg"] = message
    else:
        update += " REMOVE status_message"
    try:
        table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            UpdateExpression=update,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression="#s <> :completed",
        )
    except Exception as e:
        error_code = getattr(e, "response", {}).get("Error", {}).get("Code", "")
        if error_code == "ConditionalCheckFailedException":
            return False  # Already completed
        logger.error("Failed to mark job as completed", extra={"error": str(e)})
        return False

    # Release sync lock on connector
    _release_sync_lock(fresh_job)

    # Re-read the canonical stats so the history row reflects the batch-progress
    # update applied above (the local fresh_job copy may be stale for batch jobs).
    final_stats = stats
    try:
        final_resp = table.get_item(Key={"PK": f"JOB#{job_id}", "SK": "INFO"})
        final_stats = final_resp.get("Item", {}).get("stats", stats)
    except Exception:  # noqa: BLE001 - fall back to the stats already in scope
        final_stats = stats
    _update_sync_history(
        fresh_job.get("tenant_id", ""),
        fresh_job.get("connector_id", ""),
        job_id,
        "completed",
        final_stats,
    )

    logger.info(
        "Sync job completed",
        extra={
            "job_id": job_id,
            "connector_id": fresh_job.get("connector_id", ""),
            "stats": stats,
        },
    )
    metrics.add_metric(name="SyncJobsCompleted", unit=MetricUnit.Count, value=1)
    return True


@logger.inject_lambda_context()
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Completion monitor handler — checks active sync jobs for completion."""
    swept = _sweep_expired_intakes()
    if swept:
        logger.info("Expired sync intake functions deleted", extra={"count": swept})
    active_jobs = _check_active_jobs()

    if not active_jobs:
        return {"status": "idle", "activeJobs": 0}

    completed = 0
    for job in active_jobs:
        # Every line written while checking this job carries its id (and connector),
        # including those from helpers that only know the connector: the sync live
        # view shows a job's lines by filtering on its id.
        logger.append_keys(job_id=job.get("job_id", ""), connector_id=job.get("connector_id", ""))
        try:
            if _check_job_completion(job):
                completed += 1
        finally:
            logger.remove_keys(["job_id", "connector_id"])

    logger.info(
        "Completion check done",
        extra={
            "active": len(active_jobs),
            "completed": completed,
            "job_ids": [job.get("job_id", "") for job in active_jobs],
        },
    )

    return {
        "status": "checked",
        "activeJobs": len(active_jobs),
        "completed": completed,
    }
