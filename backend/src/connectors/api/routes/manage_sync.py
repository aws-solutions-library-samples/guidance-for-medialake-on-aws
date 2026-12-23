"""Sync operation routes: trigger, list, status, cancel."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime

import boto3
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    ForbiddenError,
    InternalServerError,
)
from aws_lambda_powertools.metrics import MetricUnit
from domain import provisioning as run_state
from domain.sources import SourceRefInvalid, normalize_source_ref
from domain.sync_engine import (
    DEFAULT_SYNC_MODE,
    WORKER,
    ReportInvalid,
    SyncModeInvalid,
    history_stats_of,
    parse_report,
    parse_sync_mode,
    sync_engine,
    worker_sync_action,
)
from domain.sync_monitor import build_batch_job_card, history_stats
from infra import sync_failures, worker_sync_jobs
from infra.sync_pipeline_gateway import SyncPipelineGateway
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import get_current_context, json_response, to_camel_case_dict
from shared_utilities.exceptions import ConflictError, MediaLakeError, NotFoundError

import sync_live
from handler import (
    _publish_event,
    app,
    declaration_for,
    lambda_client,
    logger,
    metrics,
    repository,
    tracer,
)
from models import SyncHistoryEntry, SyncJobStatus
from provisioning_guard import refuse_while_awaiting_setup, refuse_while_provisioning
from sync_job_gateway import SyncJobGateway

# Read-only monitoring view over the sync JOB# rows (owned by the sync workers). Reused across
# warm invocations; degrades to None when SYNC_JOB_TABLE is unset.
_sync_job_gateway = SyncJobGateway()

#: The sync mode that copies files (the other, ``count``, only lists and reports totals).
COPY_MODE = "copy"

_pipeline_gateway: SyncPipelineGateway | None = None


def _pipeline() -> SyncPipelineGateway:
    """The live-view gateway, built on first use (the env is the deploy's wiring)."""
    global _pipeline_gateway
    if _pipeline_gateway is None:
        env = os.environ.get
        _pipeline_gateway = SyncPipelineGateway(
            work_queue_url=env("SYNC_WORK_QUEUE_URL", ""),
            work_dlq_url=env("SYNC_WORK_DLQ_URL", ""),
            consumer_function=env("SYNC_CONSUMER_FUNCTION", ""),
            consumer_mapping_uuid=env("SYNC_CONSUMER_MAPPING_UUID", ""),
            log_groups={
                "intake": env("SYNC_INTAKE_LOG_GROUP", ""),
                "consumer": env("SYNC_CONSUMER_LOG_GROUP", ""),
                "engine": env("SYNC_ENGINE_LOG_GROUP", ""),
                "completion": env("SYNC_COMPLETION_LOG_GROUP", ""),
            },
            sqs=boto3.client("sqs"),
            cloudwatch=boto3.client("cloudwatch"),
            lambda_=boto3.client("lambda"),
            logs=boto3.client("logs"),
        )
    return _pipeline_gateway


def _owned_job(connector_id: str, job_id: str, tenant_id: str) -> tuple[dict, dict]:
    """The connector and its sync job, or 404 for anything this tenant does not own."""
    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    job_row = _sync_job_gateway.get_job(job_id)
    if (
        not job_row
        or job_row.get("connector_id") != connector_id
        or job_row.get("tenant_id") not in (tenant_id, None)
    ):
        raise NotFoundError(f"Sync job {job_id} not found")
    return item, job_row


def _refuse_worker_job(job_row: dict) -> None:
    """The batch views (S3 Batch card, pipeline, logs) describe the batch engine only."""
    if job_row.get("engine") == WORKER:
        raise ConflictError("This sync is run by the connector's own worker, not S3 Batch")


@app.get("/connectors/<connector_id>/sync/<job_id>/pipeline")
@tracer.capture_method
def get_sync_pipeline(connector_id: str, job_id: str):
    """One sync, stage by stage: Batch, intake, work queue, consumer, ingestion queue,
    with the drain estimate against the queues' 14-day retention."""
    ctx = get_current_context()
    item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    _refuse_worker_job(job_row)
    return json_response(sync_live.pipeline_view(job_row, item, _pipeline()))


@app.get("/connectors/<connector_id>/sync/<job_id>/logs")
@tracer.capture_method
def get_sync_logs(connector_id: str, job_id: str):
    """Recent log lines of a running sync (intake, consumer, engine). Not kept for
    finished syncs."""
    ctx = get_current_context()
    _item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    _refuse_worker_job(job_row)
    try:
        since = int(app.current_event.get_query_string_value("since", "0") or 0)
    except ValueError as err:
        raise BadRequestError("since must be epoch milliseconds") from err
    return json_response(sync_live.job_logs(job_row, _pipeline(), since_ms=since))


@app.get("/connectors/<connector_id>/sync/<job_id>/failures")
@tracer.capture_method
def list_sync_failures(connector_id: str, job_id: str):
    """The sync's failed objects (key, reason, attempts), one page at a time."""
    ctx = get_current_context()
    _item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    q = app.current_event.get_query_string_value
    try:
        limit = max(1, min(int(q("limit", "100") or 100), 500))
        page = sync_live.list_failures(
            _sync_job_gateway.table, job_row, cursor=q("cursor"), limit=limit
        )
    except ValueError as err:
        raise BadRequestError(str(err)) from err
    return json_response(page)


@app.get("/connectors/<connector_id>/sync/<job_id>/failures/summary")
@tracer.capture_method
def get_sync_failure_summary(connector_id: str, job_id: str):
    """Counts of the sync's failed objects by status, reason and top-level prefix,
    and the current background retry run."""
    ctx = get_current_context()
    _item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    return json_response(sync_live.failure_summary(_sync_job_gateway.table, job_row))


@app.post("/connectors/<connector_id>/sync/<job_id>/failures/retry")
@tracer.capture_method
def retry_sync_failures(connector_id: str, job_id: str):
    """Queue the sync's failed objects again (all, up to 1,000 per call, or the
    ``keys`` named), onto the sync work queue only: no Batch job, no rescan."""
    ctx = get_current_context()
    item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    body = app.current_event.json_body or {}
    keys = body.get("keys") if isinstance(body, dict) else None
    if keys is not None and (
        not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys)
    ):
        raise BadRequestError("keys must be a list of object keys")
    if job_row.get("engine") == WORKER:
        return _retry_worker_failures(item, job_row, keys, ctx)
    if keys is None:
        # All failed objects, or those matching a reason / key prefix: a background
        # run with no per-request limit.
        reason = body.get("reason") if isinstance(body, dict) else None
        prefix = body.get("prefix") if isinstance(body, dict) else None
        for name, value in (("reason", reason), ("prefix", prefix)):
            if value is not None and (not isinstance(value, str) or not value or len(value) > 1024):
                raise BadRequestError(f"{name} must be a non-empty string")
        try:
            run = sync_live.start_background_retry(
                _sync_job_gateway.table,
                lambda_client,
                os.environ.get("SYNC_RETRY_FUNCTION_ARN", ""),
                job_row,
                item,
                reason=reason,
                prefix=prefix,
                by=ctx.user_id,
            )
        except sync_live.RetryNotAllowed as err:
            raise ConflictError(str(err)) from err
        logger.info("Sync failure retry run started", extra={"job_id": job_id, **run})
        return json_response({"background": True, **run}, status_code=202)
    try:
        out = sync_live.retry_failures(
            _sync_job_gateway.table,
            _pipeline().sqs,
            os.environ.get("SYNC_WORK_QUEUE_URL", ""),
            job_row,
            item,
            keys=keys,
        )
    except sync_live.RetryNotAllowed as err:
        raise ConflictError(str(err)) from err
    except ValueError as err:
        raise BadRequestError(str(err)) from err
    logger.info("Sync failures retried", extra={"job_id": job_id, "by": ctx.user_id, **out})
    return json_response(out)


def _retry_worker_failures(item: dict, job_row: dict, keys: list[str] | None, ctx):
    """Hand a worker sync's failed objects back to its worker (up to 1,000 a call).

    The rows move to ``retrying`` first, so a second click does not send them twice;
    the worker's reports then clear the ones that succeed and count the rest again.
    """
    table = _sync_job_gateway.table
    if keys is None:
        page = sync_live.list_failures(table, job_row, cursor=None, limit=500)
        keys = [row["key"] for row in page.get("items", []) if row.get("status") == "failed"]
    claimed = sync_failures.claim_keys(table, job_row["job_id"], keys[:1000])
    if claimed:
        try:
            invoke_worker(
                item,
                "sync_retry",
                {"syncId": job_row["job_id"], "keys": claimed},
                asynchronous=True,
            )
        except WorkerCallFailed as err:
            raise ConflictError(err.message) from err
    logger.info(
        "Worker sync failures retried",
        extra={"job_id": job_row["job_id"], "by": ctx.user_id, "queued": len(claimed)},
    )
    return json_response({"queued": len(claimed), "skipped": len(keys) - len(claimed)})


@app.get("/connectors/sync-consumer")
@tracer.capture_method
def get_sync_consumer():
    """The shared sync consumer's live settings (they apply to every sync)."""
    settings = sync_live.consumer_settings(_pipeline())
    if settings is None:
        raise InternalServerError("The sync consumer's settings could not be read")
    return json_response(settings)


@app.put("/connectors/sync-consumer")
@tracer.capture_method
def put_sync_consumer():
    """Change the sync consumer's pace while syncs run. Account-wide, so platform
    operators only. Stays until changed again; a deploy only re-applies
    deploy-config connector_sync when that setting itself changes."""
    ctx = get_current_context()
    if not ctx.has_permission("platform.console:execute"):
        raise ForbiddenError("Changing the sync consumer requires platform.console:execute")
    body = app.current_event.json_body or {}
    if not isinstance(body, dict):
        raise BadRequestError("Body must be a JSON object")
    try:
        result = sync_live.update_consumer(_pipeline(), body)
    except sync_live.InvalidConsumerSettings as err:
        raise BadRequestError(str(err)) from err
    logger.info("Sync consumer settings changed", extra={"by": ctx.user_id, "settings": result})
    return json_response(result)


# The ``SYNC#`` history row is created as ``running`` and only closed to a terminal status;
# ``SyncJobStatus`` speaks the ``JOB#`` lifecycle vocabulary the sync workers write
# (pending/discovering/processing/...). ``running`` has no JOB# equivalent, so an in-flight
# history row reads as ``processing``. Any other value passes through unchanged.
_HISTORY_TO_JOB_STATUS = {"running": "processing"}


def _job_lifecycle_status(
    job_row: dict | None, history_row: dict, connector_id: str, tenant_id: str
) -> tuple[str, str | None]:
    """Return ``(status, status_message)`` for a sync job.

    The ``JOB#`` row is the live lifecycle record (discovering → processing), so it wins
    when it belongs to this connector and tenant; the history row is the fallback.
    """
    if (
        job_row
        and job_row.get("connector_id") == connector_id
        and job_row.get("tenant_id") in (tenant_id, None)
        and job_row.get("status")
    ):
        return job_row["status"], job_row.get("status_message")
    raw = history_row.get("status", "running")
    return _HISTORY_TO_JOB_STATUS.get(raw, raw), history_row.get("status_message")


def _requested_mode(declaration) -> str:
    """The ``mode`` of the request body (``count`` or ``copy``; ``copy`` when absent)."""
    body = app.current_event.json_body
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise BadRequestError("Body must be a JSON object")
    try:
        return parse_sync_mode(body.get("mode"), declaration)
    except SyncModeInvalid as err:
        raise BadRequestError(str(err)) from err


def _start_sync(
    item: dict, ctx, *, scope: str | None = None, mode: str = DEFAULT_SYNC_MODE
) -> dict:
    """Start a sync of ``item`` (one watched source when ``scope`` names it).

    The lock, then the ``SYNC#`` history row and ``ConnectorSyncStarted`` are the same for
    every engine; what then runs follows from the declaration
    (:func:`domain.sync_engine.sync_engine`). An engine that cannot be started releases
    the lock, so the connector is never left ``syncing``. ``mode`` is kept on the history
    and job rows; the first ``copy`` sync of a connector also sets its
    ``first_copy_started_at``, which a ``count`` never does.
    """
    tenant_id, user_id, connector_id = ctx.tenant_id, ctx.user_id, item["connector_id"]
    engine = sync_engine(declaration_for(item))
    if engine is None:
        raise BadRequestError("This connector type does not sync")
    if run_state.is_awaiting_setup(item):
        # The routes answer 409 CONNECTOR_AWAITING_SETUP first; this is the last guard.
        raise ConflictError("Cannot sync a connector that is waiting for its setup")
    if item.get("status") == "inactive":
        raise BadRequestError("Cannot sync inactive connector")
    if scope is not None and engine != WORKER:
        raise BadRequestError("This connector type syncs as a whole, not by source")

    sync_type = "manual" if scope is None else "source"
    # The sync id is made first and keys the lock; the history row is written only once the
    # lock is held, so a refused start leaves no orphan ``SYNC#`` row.
    job_id = str(uuid.uuid4())
    if not repository.acquire_sync_lock(tenant_id, connector_id, job_id):
        active_job_id = item.get("active_sync_job_id", "unknown")
        raise MediaLakeError(
            f"Connector is already syncing (active job: {active_job_id})",
            error_code="CONNECTOR_SYNC_RUNNING",
            status_code=409,
        )
    try:
        sync_record = repository.create_sync_record(
            tenant_id,
            connector_id,
            sync_type,
            user_id,
            triggered_by_email=ctx.email or None,
            mode=mode,
            sync_id=job_id,
        )
    except Exception:
        repository.release_sync_lock(tenant_id, connector_id, status="active")
        raise

    try:
        if engine == WORKER:
            _start_worker_sync(item, job_id, scope, mode)
        else:
            _start_batch_sync(item, job_id)
    except Exception as exc:
        repository.release_sync_lock(tenant_id, connector_id, status="active")
        repository.mark_sync_record(tenant_id, connector_id, job_id, "failed")
        logger.exception("Failed to start the sync engine; released sync lock")
        raise InternalServerError("Failed to start sync") from exc

    if mode == COPY_MODE and not item.get("first_copy_started_at"):
        # The first copy has started: the web app now offers Sync Now instead of Start copy.
        # A count never sets it. Written after the engine started, so a start that failed
        # leaves the marker unset; a failure here does not undo a sync that is running.
        try:
            repository.mark_first_copy_started(tenant_id, connector_id)
        except Exception:  # noqa: BLE001 — the sync runs; the marker is retried by the next copy
            logger.exception("Could not record the first copy start")

    logger.info(
        "Sync triggered",
        extra={"connector_id": connector_id, "sync_id": job_id, "engine": engine, "mode": mode},
    )
    _publish_event(
        "ConnectorSyncStarted",
        tenant_id,
        user_id,
        {"connectorId": connector_id, "syncId": job_id, "type": sync_type},
    )
    return {
        "connectorId": connector_id,
        "syncId": job_id,
        "status": "syncing",
        "type": sync_type,
        "mode": mode,
        "startedAt": sync_record["started_at"],
        **({"sourceRef": scope} if scope is not None else {}),
    }


def _start_batch_sync(item: dict, job_id: str) -> None:
    """The batch engine (S3 Batch Operations), invoked asynchronously. Without it the
    connector would sit in ``syncing`` forever: no ``JOB#`` row would be created, so the
    completion monitor would never find a job to complete."""
    sync_lambda_arn = os.environ.get("SYNC_LAMBDA_ARN", "")
    if not sync_lambda_arn:
        raise RuntimeError("SYNC_LAMBDA_ARN is not configured")
    lambda_client.invoke(
        FunctionName=sync_lambda_arn,
        InvocationType="Event",
        Payload=json.dumps(
            {
                "jobId": job_id,
                "connectorId": item["connector_id"],
                "tenantId": item["tenant_id"],
                "bucketName": (item.get("config") or {}).get("bucketName", ""),
            }
        ).encode("utf-8"),
    )


def _start_worker_sync(item: dict, job_id: str, scope: str | None, mode: str) -> None:
    """The worker engine: the job row, then ``sync`` on the connector's own worker."""
    if not _sync_job_gateway.enabled:
        raise RuntimeError("SYNC_JOB_TABLE is not configured")
    worker_sync_jobs.create_job(
        _sync_job_gateway.table,
        job_id=job_id,
        connector_id=item["connector_id"],
        tenant_id=item["tenant_id"],
        scope=scope,
        mode=mode,
    )
    invoke_worker(
        item,
        "sync",
        worker_sync_action(job_id, mode, scope),
        asynchronous=True,
    )


@app.post("/connectors/<connector_id>/sync")
@tracer.capture_method
def trigger_sync(connector_id: str):
    """Sync a connector: every object in its scope that the catalog lacks."""
    ctx = get_current_context()
    metrics.add_metric(name="TriggerSync", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    if (blocked := refuse_while_awaiting_setup(item, command="sync")) is not None:
        return blocked
    mode = _requested_mode(declaration_for(item))
    return json_response(_start_sync(item, ctx, mode=mode))


@app.post("/connectors/<connector_id>/sources/<source_ref>/sync")
@tracer.capture_method
def trigger_source_sync(connector_id: str, source_ref: str):
    """Sync one watched source of a connector whose worker runs its own sync.

    The body's ``mode`` (``count`` or ``copy``) is read as :func:`trigger_sync` reads it."""
    ctx = get_current_context()
    metrics.add_metric(name="TriggerSourceSync", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    if (blocked := refuse_while_awaiting_setup(item, command="sync")) is not None:
        return blocked
    if not declaration_for(item).supports("sources"):
        raise BadRequestError("This connector type does not watch sources")
    try:
        ref = normalize_source_ref(source_ref)
    except SourceRefInvalid as err:
        raise BadRequestError(str(err)) from err
    if not repository.get_source(ctx.tenant_id, connector_id, ref):
        raise NotFoundError(f"Source {ref} is not watched by connector {connector_id}")
    mode = _requested_mode(declaration_for(item))
    return json_response(_start_sync(item, ctx, scope=ref, mode=mode))


@app.post("/connectors/<connector_id>/sync/<job_id>/report")
@tracer.capture_method
def report_sync(connector_id: str, job_id: str):
    """A worker reports its sync's progress, failures and end (worker engine only).

    Only the connector's own worker may report (``callerConnectorId`` from its signed
    identity); a report for a job that is not this connector's worker sync is refused.
    A report on a finished sync (a retried copy that ended later) updates its failure
    rows and error count only.
    """
    ctx = get_current_context()
    if not _is_connector_worker_of(ctx, connector_id):
        raise ForbiddenError("Only the connector's own worker reports its sync")
    item, job_row = _owned_job(connector_id, job_id, ctx.tenant_id)
    if job_row.get("engine") != WORKER:
        raise ConflictError("This sync is not run by the connector's worker")
    try:
        report = parse_report(app.current_event.json_body)
    except ReportInvalid as err:
        raise BadRequestError(str(err)) from err
    was_running = job_row.get("status") == "processing"
    try:
        job = worker_sync_jobs.apply_report(_sync_job_gateway.table, job_row, report)
    except sync_failures.SyncJobGone as err:
        # Cancelled or deleted (a tenant erasure) since the row was read: nothing is written.
        raise ConflictError("This sync was cancelled or does not exist") from err
    # A report on a finished job only corrects its failure rows: the lock and the
    # history row were settled when the job ended.
    if was_running and report.terminal and job.get("status") in ("completed", "failed"):
        repository.release_sync_lock(ctx.tenant_id, connector_id, status="active")
        repository.mark_sync_record(
            ctx.tenant_id,
            connector_id,
            job_id,
            job["status"],
            stats=history_stats_of(job.get("stats") or {}),
        )
        logger.info(
            "Worker sync finished",
            extra={"connector_id": connector_id, "job_id": job_id, "status": job["status"]},
        )
    return json_response({"syncId": job_id, "status": job.get("status")})


def _is_connector_worker_of(ctx, connector_id: str) -> bool:
    """Whether the signed caller is ``connector_id``'s worker (the authorizer forwards
    the calling role's ``ConnectorId`` tag as ``callerConnectorId``)."""
    if getattr(ctx, "is_service", False) is not True:
        return False
    claims = getattr(ctx, "raw_claims", None)
    caller = claims.get("callerConnectorId") if isinstance(claims, dict) else None
    return isinstance(caller, str) and caller.strip() == connector_id


@app.get("/connectors/<connector_id>/sync")
@tracer.capture_method
def list_sync_jobs(connector_id: str):
    """List sync jobs for a connector."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    limit = max(1, min(int(app.current_event.get_query_string_value("limit", "20")), 100))
    status_filter = app.current_event.get_query_string_value("status")

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    history = repository.list_sync_history(tenant_id, connector_id, limit)
    # The job rows hold the live counts (a retry of failed objects corrects them).
    jobs = _sync_job_gateway.get_jobs([h.get("sync_id", "") for h in history])
    entries = []
    for h in history:
        if status_filter and h.get("status") != status_filter:
            continue
        entries.append(
            SyncHistoryEntry(
                syncId=h["sync_id"],
                type=h.get("type", "manual"),
                status=h.get("status", "completed"),
                startedAt=h.get("started_at", ""),
                completedAt=h.get("completed_at"),
                stats=history_stats(h.get("stats", {}), jobs.get(h.get("sync_id", ""))),
                triggeredBy=h.get("triggered_by", "unknown"),
                triggeredByEmail=h.get("triggered_by_email"),
                mode=h.get("mode"),
            ).model_dump(mode="json", exclude_none=True)
        )
    wire = [_history_wire(entry) for entry in entries]
    return json_response(wire, convert_case=False)


def _history_wire(entry: dict) -> dict:
    """One history entry as served: every key camelCase, its ``stats`` included. The two
    scanned totals of a count are ``totalObjectsScanned`` and ``totalBytesScanned``; each is
    absent when the worker reported none."""
    return to_camel_case_dict(entry)


@app.get("/connectors/<connector_id>/sync/<job_id>")
@tracer.capture_method
def get_sync_status(connector_id: str, job_id: str):
    """Get sync job status."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetSyncStatus", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    # Look up sync record from history
    history = repository.list_sync_history(tenant_id, connector_id, limit=50)
    sync_record = next((h for h in history if h.get("sync_id") == job_id), None)
    if not sync_record:
        raise NotFoundError(f"Sync job {job_id} not found")

    stats = sync_record.get("stats", {})
    total_to_process = stats.get("total_objects_to_process", 0)
    total_processed = stats.get("objects_processed", 0)
    progress_pct = (total_processed / total_to_process * 100) if total_to_process > 0 else 0.0

    # Overlay the live lifecycle status on the history row so the response below keeps
    # reading one record.
    status, status_message = _job_lifecycle_status(
        _sync_job_gateway.get_job(job_id), sync_record, connector_id, tenant_id
    )
    sync_record = {**sync_record, "status": status, "status_message": status_message}

    return json_response(
        SyncJobStatus(
            jobId=job_id,
            connectorId=connector_id,
            status=sync_record.get("status", "running"),
            statusMessage=sync_record.get("status_message"),
            progressPct=round(progress_pct, 1),
            stats=stats,
            createdAt=sync_record.get("started_at", ""),
            updatedAt=sync_record.get("completed_at"),
        ).model_dump(mode="json", exclude_none=True)
    )


@app.get("/connectors/<connector_id>/sync/<job_id>/batch")
@tracer.capture_method
def get_sync_batch_job(connector_id: str, job_id: str):
    """S3 Batch Operations job-monitoring card for a sync run.

    Surfaces the batch job id, normalized status, discovered/processed/remaining progress,
    succeeded/failed task counts, the "Same Worker vX" transparency badge, an ETA, and the
    completion-report location. Tenant-isolated: the connector must belong to the caller's
    tenant and the job must belong to that connector.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetSyncBatchJob", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    job_row = _sync_job_gateway.get_job(job_id)
    if (
        not job_row
        or job_row.get("connector_id") != connector_id
        or job_row.get("tenant_id") not in (tenant_id, None)
    ):
        raise NotFoundError(f"Sync job {job_id} not found")

    _refuse_worker_job(job_row)
    card = build_batch_job_card(
        job_row,
        deployed_version=item.get("deployed_version"),
        reports_bucket=os.environ.get("REPORTS_BUCKET") or None,
    )
    return json_response(card)


@app.post("/connectors/<connector_id>/sync/<job_id>/cancel")
@tracer.capture_method
def cancel_sync(connector_id: str, job_id: str):
    """Cancel an active sync job."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="CancelSync", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    active_job = item.get("active_sync_job_id", "NONE")
    if active_job == "NONE" or active_job != job_id:
        raise BadRequestError(f"Job {job_id} is not the active sync job")

    # Release the sync lock and set status back to active
    repository.release_sync_lock(tenant_id, connector_id, status="active")

    # Close out the SYNC# history row so sync history does not stay stuck at "running".
    repository.mark_sync_record(tenant_id, connector_id, job_id, "cancelled")

    logger.info(
        "Sync cancelled",
        extra={"connector_id": connector_id, "job_id": job_id},
    )

    _publish_event(
        "ConnectorSyncCancelled",
        tenant_id,
        user_id,
        {
            "connectorId": connector_id,
            "syncId": job_id,
            "reason": "cancelled_by_user",
            "cancelledBy": user_id,
        },
    )

    return json_response(
        {
            "connectorId": connector_id,
            "jobId": job_id,
            "status": "cancelled",
            "cancelledBy": user_id,
            "cancelledAt": datetime.now(UTC).isoformat(),
        }
    )
