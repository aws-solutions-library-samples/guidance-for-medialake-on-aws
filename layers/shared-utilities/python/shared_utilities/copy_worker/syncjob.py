"""The counters of one sync the platform asked this worker to run.

``POST /connectors/{id}/sync`` creates the platform's job; this module keeps its totals in
the connector's own partition (``SYNCJOB#{syncId}``), because a report carries absolute
numbers and the listing and the copy function both add to them. A sync is finished when its
listing is done and every copy it queued has ended (copied or failed for good); whichever
side ends last sends the final report.

A ``count`` sync copies nothing: it ends with its listing and reports ``total_objects_scanned``
and ``total_bytes_scanned``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from .state import JOB_PREFIX, Rows, now_iso

logger = logging.getLogger(__name__)

RUNNING = "running"
COMPLETED = "completed"

#: The counters a sync keeps and the platform's report names for them (the platform's
#: ``REPORT_STATS``).
STATS = {
    "scanned": "total_objects_scanned",
    "queued": "total_objects_to_process",
    "processed": "total_objects_processed",
    "created": "objects_created",
    "updated": "objects_updated",
    "skipped": "objects_skipped",
    "errors": "errors",
    "bytes": "bytes_copied",
    "bytes_scanned": "total_bytes_scanned",
}


def create(
    rows: Rows, sync_id: str, mode: str, scope: str | None = None, now: datetime | None = None
) -> None:
    rows.update(
        f"{JOB_PREFIX}{sync_id}",
        sets={
            "sync_id": sync_id,
            "mode": mode,
            "scope": scope or "",
            "status": RUNNING,
            "walk_done": False,
            "started_at": now_iso(now),
        },
        adds={"outstanding": 0, **dict.fromkeys(STATS, 0)},
    )


def add(rows: Rows, sync_id: str, **counters: int) -> None:
    amounts = {name: int(value) for name, value in counters.items() if value}
    if amounts:
        rows.update(f"{JOB_PREFIX}{sync_id}", adds=amounts)


def stats_of(row: Mapping[str, Any]) -> dict[str, int]:
    return {report: max(0, int(row.get(name) or 0)) for name, report in STATS.items()}


def mark_listing_done(rows: Rows, sync_id: str) -> None:
    rows.update(f"{JOB_PREFIX}{sync_id}", sets={"walk_done": True})


def try_finish(rows: Rows, platform: Any, sync_id: str) -> bool:
    """Send the final report when the listing is done and nothing is outstanding. Once only."""
    from botocore.exceptions import ClientError

    row = rows.sync_job(sync_id)
    if (
        row is None
        or row.get("status") != RUNNING
        or not row.get("walk_done")
        or int(row.get("outstanding") or 0) > 0
    ):
        return False
    try:
        updated = rows.update(
            f"{JOB_PREFIX}{sync_id}",
            sets={"status": COMPLETED},
            condition="#st = :running",
            condition_names={"#st": "status"},
            condition_values={":running": RUNNING},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
    try:
        platform.report_sync(sync_id, status=COMPLETED, stats=stats_of(updated))
    except Exception as exc:
        logger.warning(
            "Final sync report failed", extra={"sync_id": sync_id, "error_type": type(exc).__name__}
        )
    return True
