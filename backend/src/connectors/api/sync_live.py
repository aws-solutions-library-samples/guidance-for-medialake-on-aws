"""The sync live view: one running sync's pipeline, its recent logs, and the
consumer settings an operator may change while it runs.

Thin over ``domain.sync_pipeline`` (shaping, validation) and
``infra.sync_pipeline_gateway`` (AWS). A finished sync is shaped from its job row
alone; no queues, functions or logs are read for it.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from domain.sync_pipeline import (
    InvalidConsumerSettings,
    build_pipeline_view,
    validate_consumer_change,
)
from domain.worker_settings import config_of
from infra import sync_failures
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch

__all__ = [
    "InvalidConsumerSettings",
    "RetryNotAllowed",
    "job_logs",
    "list_failures",
    "pipeline_view",
    "failure_summary",
    "retry_failures",
    "start_background_retry",
    "update_consumer",
]

#: Keys one retry request may name, and failed rows one "retry all" queues.
MAX_RETRY = 1000


class RetryNotAllowed(RuntimeError):
    """The sync is not in a state where its failures can be retried."""


_LIVE = {"pending", "discovering", "processing"}
_EDITABLE = (
    "maxConcurrency",
    "batchSize",
    "batchingWindowSeconds",
    "reservedConcurrency",
    "lookupConcurrency",
)


def _live(job: dict[str, Any]) -> bool:
    return job.get("status") in _LIVE


def pipeline_view(job: dict[str, Any], connector: dict[str, Any], gateway: Any) -> dict[str, Any]:
    if not _live(job):
        return build_pipeline_view(
            job, queues=None, consumer=None, intake=None, recent_rate_per_second=None
        )
    queues = {
        "work": gateway.queue_state(gateway.work_queue_url),
        "workDlq": gateway.queue_state(gateway.work_dlq_url),
        "ingestion": gateway.queue_state(connector.get("sqs_queue_url", "")),
    }
    return build_pipeline_view(
        job,
        queues={k: v for k, v in queues.items() if v is not None},
        consumer=gateway.consumer_settings(),
        intake=gateway.intake_state((job.get("metadata") or {}).get("intake_function")),
        recent_rate_per_second=gateway.recent_rate_per_second(),
    )


def job_logs(
    job: dict[str, Any], gateway: Any, *, since_ms: int, limit: int = 200
) -> dict[str, Any]:
    """Recent log lines for a running sync; historical logs are not offered."""
    if not _live(job):
        return {"available": False, "lines": []}
    started = job.get("create_time") or job.get("started_at")
    if started:
        start_ms = int(
            datetime.fromisoformat(str(started).replace("Z", "+00:00")).timestamp() * 1000
        )
        since_ms = max(since_ms, start_ms)
    return {
        "available": True,
        "lines": gateway.recent_logs(job["job_id"], since_ms=since_ms, limit=limit),
    }


def consumer_settings(gateway: Any) -> dict[str, Any] | None:
    return gateway.consumer_settings()


def update_consumer(gateway: Any, change: dict[str, Any]) -> dict[str, Any]:
    """Validate ``change`` against the current settings, apply it, return the result."""
    current = gateway.consumer_settings()
    if current is None:
        raise RuntimeError("the sync consumer's settings could not be read")
    before = {k: current[k] for k in _EDITABLE}
    after = validate_consumer_change(before, change)
    gateway.apply_consumer_settings(before, after)
    return {**after, "enabled": current.get("enabled")}


def _encode(start: dict | None) -> str | None:
    if not start:
        return None
    return base64.urlsafe_b64encode(json.dumps(start).encode()).decode()


def _decode(cursor: str | None, job_id: str) -> dict | None:
    if not cursor:
        return None
    try:
        start = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError as err:
        raise ValueError("cursor is not valid") from err
    if not isinstance(start, dict) or start.get("PK") != f"JOB#{job_id}":
        raise ValueError("cursor is not valid for this sync")
    if not str(start.get("SK", "")).startswith(sync_failures.PREFIX):
        raise ValueError("cursor is not valid for this sync")
    return {"PK": start["PK"], "SK": start["SK"]}


def list_failures(
    table: Any, job: dict[str, Any], *, cursor: str | None, limit: int
) -> dict[str, Any]:
    """One page of a sync's failed objects, with an opaque cursor for the next."""
    page = sync_failures.list_page(
        table, job["job_id"], limit=limit, start=_decode(cursor, job["job_id"])
    )
    return {"items": page["items"], "nextCursor": _encode(page["next"])}


_BATCH_RUNNING = ("New", "Preparing", "Ready", "Active", "Pausing", "Paused")


def failure_summary(table: Any, job: dict[str, Any]) -> dict[str, Any]:
    """Counts of a sync's failed objects (status, reason, prefix) and the current run."""
    return {
        **sync_failures.summarize(table, job["job_id"]),
        "run": sync_failures.get_run(table, job["job_id"]),
    }


def start_background_retry(
    table: Any,
    lambda_client: Any,
    function_arn: str,
    job: dict[str, Any],
    connector: dict[str, Any],
    *,
    reason: str | None,
    prefix: str | None,
    by: str,
) -> dict[str, Any]:
    """Retry every failed object matching ``reason`` / ``prefix``, in the background.

    One run per sync at a time. The worker pages through all of them, so there is no
    per-request limit.
    """
    if (job.get("metadata") or {}).get("batch_status") in _BATCH_RUNNING:
        raise RetryNotAllowed("S3 Batch is still queueing this sync; retry when it has finished")
    job_id = job["job_id"]
    try:
        run = sync_failures.start_run(table, job_id, reason=reason, prefix=prefix, by=by)
    except sync_failures.RunInProgress as err:
        raise RetryNotAllowed(str(err)) from err
    payload = {
        "jobId": job_id,
        "runId": run["runId"],
        "connectorId": job.get("connector_id", ""),
        "tenantId": job.get("tenant_id", ""),
        "bucketName": job.get("bucket_name") or config_of(connector).get("bucketName", ""),
        "targetQueueUrl": connector.get("sqs_queue_url", ""),
        **({"reason": reason} if reason else {}),
        **({"prefix": prefix} if prefix else {}),
    }
    try:
        lambda_client.invoke(
            FunctionName=function_arn, InvocationType="Event", Payload=json.dumps(payload)
        )
    except Exception as err:
        sync_failures.finish_run(table, job_id, run["runId"], status="failed", error=str(err))
        raise
    return run


def retry_failures(
    table: Any,
    sqs: Any,
    work_queue_url: str,
    job: dict[str, Any],
    connector: dict[str, Any],
    *,
    keys: list[str] | None,
    limit: int = MAX_RETRY,
) -> dict[str, Any]:
    """Queue a sync's failed objects again: all of them (up to ``limit``) or ``keys``.

    Only onto the sync work queue: no Batch job and no rescan. Refused while Batch
    is still queueing the sync (its intake would queue the same keys from the
    generated list), and for more than ``MAX_RETRY`` named keys.
    """
    if keys is not None and len(keys) > MAX_RETRY:
        raise ValueError(f"at most {MAX_RETRY} keys per retry")
    meta = job.get("metadata") or {}
    if meta.get("batch_status") in _BATCH_RUNNING:
        raise RetryNotAllowed("S3 Batch is still queueing this sync; retry when it has finished")
    job_id = job["job_id"]
    claimed, more = sync_failures.claim_for_retry(table, job_id, keys=keys, limit=limit)
    base = {
        "connectorId": job.get("connector_id", ""),
        "tenantId": job.get("tenant_id", ""),
        "syncJobId": job_id,
        "bucketName": job.get("bucket_name") or config_of(connector).get("bucketName", ""),
        "targetQueueUrl": connector.get("sqs_queue_url", ""),
    }
    queued = 0
    for i in range(0, len(claimed), 10):
        chunk = claimed[i : i + 10]
        (resp,) = send_message_batch(
            work_queue_url,
            [{"body": {**base, "key": key, "retry": True}} for key in chunk],
            tenant_id=base["tenantId"] or PLATFORM_TENANT,
            client=sqs,
        )
        failed = {int(f["Id"]) for f in resp.get("Failed") or []}
        queued += len(chunk) - len(failed)
        for n in failed:
            sync_failures.record_retry_failure(
                table, job_id, chunk[n], "could not be queued for retry"
            )
    return {"queued": queued, "more": more}
