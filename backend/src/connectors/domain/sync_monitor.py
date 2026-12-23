"""Pure S3 Batch Operations sync-job monitoring shaping.

Maps a raw sync ``JOB#`` row (plus the S3 Batch Operations ``describe_job`` ``ProgressSummary``
that the completion monitor persists onto it) into the normalized job-card the Sync & Jobs tab
renders: the S3 Batch job id, a normalized status, discovered/processed/remaining progress,
succeeded/failed task counts, the "Same Worker vX" transparency badge, an ETA, and the
completion-report location.

No AWS calls happen here — the completion monitor performs the ``describe_job`` and persists what
it read; this module shapes that persisted state so the API read is a clean, deterministic
projection (and so every branch is unit-testable without moto).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .sync_engine import scanned_totals
from .sync_keys import report_prefix

# S3 Batch Operations job status -> normalized job-card vocabulary.
_BATCH_STATUS: dict[str, str] = {
    "New": "queued",
    "Preparing": "queued",
    "Suspended": "queued",
    "Ready": "queued",
    "Active": "running",
    "Pausing": "running",
    "Paused": "running",
    "Completing": "running",
    "Complete": "completed",
    "Cancelling": "cancelled",
    "Cancelled": "cancelled",
    "Failed": "failed",
}

# Sync ``JOB#`` row lifecycle status -> normalized (fallback before a batch job exists, e.g.
# while discovery is still generating the S3 Inventory report).
_JOB_STATUS: dict[str, str] = {
    "pending": "queued",
    "discovering": "running",
    "processing": "running",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
}

NORMALIZED_STATUSES = frozenset({"queued", "running", "completed", "failed", "cancelled"})


def map_batch_status(s3_status: str | None) -> str | None:
    """Map an S3 Batch Operations job status to the normalized job-card vocabulary."""
    if not s3_status:
        return None
    return _BATCH_STATUS.get(s3_status)


_TERMINAL = frozenset({"completed", "failed", "cancelled"})


def normalize_status(job_status: str | None, batch_status: str | None) -> str:
    """Prefer the live S3 Batch status; fall back to the ``JOB#`` row lifecycle status.

    Except when the row is already terminal and the batch status is not. The completion
    monitor marks the row ``completed`` the moment every object is accounted for and
    then stops sweeping it — so a batch status persisted on its last sweep (typically
    ``Completing``, when a re-sync skips every object and finishes in seconds) is never
    updated again. Letting that stale value win reported a finished sync as "running"
    forever: a client polling a sync that completed in 35 seconds kept seeing it as
    running.
    """
    mapped = map_batch_status(batch_status)
    row = _JOB_STATUS.get((job_status or "").lower())
    if row in _TERMINAL and mapped not in _TERMINAL:
        return row
    if mapped:
        return mapped
    return row or "queued"


def compute_progress(stats: dict[str, Any]) -> dict[str, int]:
    """Derive discovered/processed/remaining from a ``JOB#`` stats block (never negative)."""
    discovered = int(stats.get("total_objects_to_process") or 0)
    processed = int(stats.get("total_objects_processed") or 0)
    if discovered:
        processed = min(processed, discovered)
        remaining = max(discovered - processed, 0)
    else:
        remaining = 0
    return {"discovered": discovered, "processed": processed, "remaining": remaining}


def task_counts(stats: dict[str, Any]) -> dict[str, int]:
    """Succeeded/failed S3 Batch task counts (falls back to processed/errors before batch data)."""
    succeeded = int(stats.get("tasks_succeeded", stats.get("total_objects_processed", 0)) or 0)
    failed = int(stats.get("tasks_failed", stats.get("errors", 0)) or 0)
    return {"succeeded": succeeded, "failed": failed}


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def compute_eta_seconds(
    started_at: str | None, discovered: int, processed: int, now: datetime
) -> int | None:
    """Estimate remaining seconds from elapsed time and processed fraction.

    Returns ``None`` when there is not enough signal (nothing processed, nothing discovered, or
    already complete) — the UI shows an ETA only when it is meaningful, never a fabricated one.
    """
    if discovered <= 0 or processed <= 0 or processed >= discovered:
        return None
    start = _parse_iso(started_at)
    if start is None:
        return None
    elapsed = (now - start).total_seconds()
    if elapsed <= 0:
        return None
    rate = processed / elapsed  # objects/sec
    if rate <= 0:
        return None
    return int((discovered - processed) / rate)


def completion_report_location(
    reports_bucket: str | None, connector_id: str, job_id: str
) -> str | None:
    """The ``s3://`` prefix the S3 Batch Operations FailedTasksOnly report is written under.

    Mirrors the sync engine's ``Report.Prefix`` (:func:`sync_keys.report_prefix`).
    """
    if not reports_bucket or not connector_id or not job_id:
        return None
    return f"s3://{reports_bucket}/{report_prefix(connector_id, job_id)}"


def worker_version_badge(deployed_version: str | None) -> str:
    """The "Same Worker vX" transparency badge shown on the job card.

    ``deployed_version`` is stored as ``{type}#{semver}`` (e.g. ``s3#3.0.0``); the badge
    shows only the semver ("Same Worker v3.0.0", not "vs3#3.0.0").
    """
    if not deployed_version:
        return "Same Worker vunknown"
    semver = deployed_version.split("#", 1)[-1]
    return f"Same Worker v{semver}"


def build_batch_job_card(
    job_row: dict[str, Any],
    *,
    deployed_version: str | None = None,
    reports_bucket: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Shape a sync ``JOB#`` row into the Sync & Jobs monitoring card (camelCase wire shape)."""
    now = now or datetime.now(UTC)
    stats = job_row.get("stats") or {}
    metadata = job_row.get("metadata") or {}
    connector_id = job_row.get("connector_id", "")
    job_id = job_row.get("job_id", "")

    progress = compute_progress(stats)
    status = normalize_status(job_row.get("status"), metadata.get("batch_status"))
    eta = compute_eta_seconds(
        job_row.get("create_time") or job_row.get("started_at"),
        progress["discovered"],
        progress["processed"],
        now,
    )
    report = metadata.get("completion_report") or completion_report_location(
        reports_bucket, connector_id, job_id
    )
    return {
        "jobId": job_id,
        "connectorId": connector_id,
        "batchJobId": metadata.get("batch_job_id"),
        "status": status,
        "statusMessage": job_row.get("status_message"),
        "progress": progress,
        "taskCounts": task_counts(stats),
        "workerVersion": deployed_version,
        "workerBadge": worker_version_badge(deployed_version),
        "etaSeconds": eta,
        "completionReport": (
            {"location": report, "scope": "failed_tasks_only"} if report else None
        ),
        "updatedAt": job_row.get("last_updated"),
    }


def history_stats(stored: dict[str, Any], job_row: dict[str, Any] | None) -> dict[str, Any]:
    """A Sync History row's counts: the job's live ones when its row exists.

    The connector-table history row copies the job's counts once, at completion; a
    later retry of failed objects corrects the job row only. ``objects_processed``
    includes failed objects (a failed object counts as processed so the sync can
    finish), so the total is the job's own object count, never processed + errors.
    """
    if not job_row:
        return dict(stored)
    s = job_row.get("stats") or {}
    total = int(s.get("total_objects_to_process") or 0) or int(s.get("total_batch_tasks") or 0)
    return {
        "objects_processed": int(s.get("total_objects_processed") or 0),
        "objects_total": total,
        "objects_created": int(s.get("objects_created") or 0),
        "objects_updated": int(s.get("objects_updated") or 0),
        "objects_skipped": int(s.get("objects_skipped") or 0),
        "errors": int(s.get("errors") or 0),
        # A count's totals, when the worker reported them.
        **scanned_totals(s),
    }
