"""A running sync, stage by stage, and whether its backlog drains in time.

Pure shaping (no AWS calls): the API reads the job row, the queues, the consumer's
event source and the intake function, and this module turns them into the view the
Sync History tab renders. A sync moves through:

    S3 Batch (lists the bucket) -> intake Lambda (per sync, reserved concurrency)
    -> sync work queue -> consumer (shared; its settings set the pace)
    -> the connector's ingestion queue -> the connector worker and the pipelines

Every SQS queue keeps a message at most 14 days, counted from when it was first
sent. ``drain`` compares the remaining work with the time the oldest waiting
message has left, so an operator sees a backlog that would expire before it does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

#: The SQS maximum, and what the sync queues are set to.
RETENTION_SECONDS = 14 * 86400

#: Live-adjustable consumer settings and their limits (SQS event sources and Lambda).
CONSUMER_LIMITS: dict[str, tuple[int, int]] = {
    "maxConcurrency": (2, 1000),
    "batchSize": (1, 10000),
    "batchingWindowSeconds": (0, 300),
    "lookupConcurrency": (1, 64),
    "reservedConcurrency": (2, 900),
}

_LIVE = {"pending", "discovering", "processing"}


class InvalidConsumerSettings(ValueError):
    """A consumer settings change the event source or Lambda would refuse."""


def validate_consumer_change(current: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """Merge ``change`` into ``current`` and check the result; return the merged settings."""
    unknown = set(change) - set(CONSUMER_LIMITS)
    if unknown:
        raise InvalidConsumerSettings(f"unknown setting(s): {', '.join(sorted(unknown))}")
    merged = {**current, **change}
    for key, (lo, hi) in CONSUMER_LIMITS.items():
        value = merged.get(key)
        if key == "reservedConcurrency" and value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
            raise InvalidConsumerSettings(f"{key} must be a whole number from {lo} to {hi}")
    if merged["batchSize"] > 10 and merged["batchingWindowSeconds"] < 1:
        raise InvalidConsumerSettings("batchSize above 10 needs a batching window of at least 1 s")
    reserved = merged.get("reservedConcurrency")
    if reserved is not None and reserved < merged["maxConcurrency"]:
        raise InvalidConsumerSettings(
            "reservedConcurrency must be at least maxConcurrency, or the consumer throttles itself"
        )
    return merged


def _progress(stats: dict[str, Any]) -> dict[str, int]:
    # Generated mode writes the total only when Batch completes; until then Batch's
    # task count (persisted by the completion monitor) is the total.
    total = int(stats.get("total_objects_to_process") or 0) or int(
        stats.get("total_batch_tasks") or 0
    )
    processed = int(stats.get("total_objects_processed") or 0)
    if total:
        processed = min(processed, total)
    return {
        "total": total,
        "processed": processed,
        "errors": int(stats.get("errors") or 0),
        "remaining": max(total - processed, 0),
    }


def _drain(
    progress: dict[str, int],
    queues: dict[str, Any] | None,
    rate: float | None,
    live: bool,
    elapsed: int | None = None,
) -> dict[str, Any]:
    oldest = 0
    for q in (queues or {}).values():
        oldest = max(oldest, int((q or {}).get("oldestAgeSeconds") or 0))
    left = max(RETENTION_SECONDS - oldest, 0)
    remaining = progress["remaining"]
    if (not rate or rate <= 0) and elapsed and elapsed > 0 and progress["processed"]:
        # CloudWatch's queue metrics lag minutes behind; the average does not.
        rate = progress["processed"] / elapsed
    known = live and progress["total"] > 0
    eta = int(remaining / rate) if known and rate and rate > 0 else None
    required = (remaining / left) if known and left > 0 else None
    within = None if eta is None else eta <= left
    return {
        "etaSeconds": eta,
        "ratePerSecond": rate,
        "oldestMessageAgeSeconds": oldest,
        "retentionSeconds": RETENTION_SECONDS,
        "retentionLeftSeconds": left,
        "requiredRatePerSecond": required,
        "withinRetention": within,
    }


def build_pipeline_view(
    job_row: dict[str, Any],
    *,
    queues: dict[str, Any] | None,
    consumer: dict[str, Any] | None,
    intake: dict[str, Any] | None,
    recent_rate_per_second: float | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The Sync History tab's live view of one sync (camelCase wire shape)."""
    now = now or datetime.now(UTC)
    stats = job_row.get("stats") or {}
    meta = job_row.get("metadata") or {}
    live = job_row.get("status") in _LIVE
    progress = _progress(stats)
    queues = queues or {}

    def backlog(name: str) -> int | None:
        q = queues.get(name)
        if not q:
            return None
        return int(q.get("visible", 0)) + int(q.get("inFlight", 0)) + int(q.get("delayed", 0))

    stages = [
        {
            "id": "batch",
            "batchJobId": meta.get("batch_job_id"),
            "status": meta.get("batch_status"),
            "tasksSucceeded": stats.get("tasks_succeeded"),
            "tasksFailed": stats.get("tasks_failed"),
            "totalTasks": stats.get("total_batch_tasks") or progress["total"] or None,
        },
        {
            "id": "intake",
            "functionName": (intake or {}).get("name") or meta.get("intake_function"),
            "exists": bool((intake or {}).get("exists")),
            "reservedConcurrency": (intake or {}).get("reservedConcurrency"),
            "keptUntil": meta.get("intake_expires_at"),
        },
        {
            "id": "workQueue",
            **(queues.get("work") or {}),
            "backlog": backlog("work"),
            "deadLetter": (queues.get("workDlq") or {}).get("visible"),
        },
        {"id": "consumer", **(consumer or {})},
        {"id": "ingestion", **(queues.get("ingestion") or {}), "backlog": backlog("ingestion")},
    ]
    started = job_row.get("create_time") or job_row.get("started_at")
    elapsed = None
    if started:
        try:
            elapsed = int(
                (now - datetime.fromisoformat(str(started).replace("Z", "+00:00"))).total_seconds()
            )
        except ValueError:
            elapsed = None
    return {
        "jobId": job_row.get("job_id"),
        "connectorId": job_row.get("connector_id"),
        "status": job_row.get("status"),
        "statusMessage": job_row.get("status_message"),
        "manifestMode": meta.get("manifest_mode"),
        "live": live,
        "startedAt": started,
        "elapsedSeconds": elapsed,
        "progress": progress,
        "stages": stages,
        "drain": _drain(progress, queues, recent_rate_per_second, live, elapsed),
        "updatedAt": job_row.get("last_updated"),
    }
