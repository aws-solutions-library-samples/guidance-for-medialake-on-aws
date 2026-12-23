"""The ``stats`` action: what the connector's page shows, from its own rows.

Read-only and bounded. Counts are taken by reading the file rows with a projection of
``status`` and ``size`` only, at most :data:`MAX_FILE_ROWS` of them. There are no running
counters: a row changes state in several places (the listing, hints, the copy function and
the report function), and a counter that misses one transition stays wrong until the
connector is deleted. A partition larger than the cap answers ``exact: false`` with the
counts of the rows read. The answer is kept for :data:`CACHE_SECONDS` in the container.

The first block, ``copies``, is the one every landing worker answers (design A.7): the
platform's overview reads it without knowing the type.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from . import state

#: The most file rows one answer reads.
MAX_FILE_ROWS = 20_000
#: The most copy ledger rows read (the open copies are bounded by ``maxCopyRuns`` anyway).
MAX_COPY_ROWS = 500
#: How long an answer is reused by the container that made it.
CACHE_SECONDS = 20.0


def _count_files(rows: state.Rows) -> dict[str, Any]:
    from boto3.dynamodb.conditions import Key

    counts = {
        state.QUEUED: 0,
        state.COPIED: 0,
        state.FAILED: 0,
        state.REMOVED: 0,
        state.SKIPPED: 0,
    }
    skip_reasons: dict[str, int] = {}
    copied_bytes = 0
    update_failed = 0
    read = 0
    exact = True
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(rows.pk) & Key("SK").begins_with(state.FILE_PREFIX),
        "ProjectionExpression": "#st, #sz, copied_version_id, asset_update_error, skip_reason",
        "ExpressionAttributeNames": {"#st": "status", "#sz": "size"},
    }
    while exact:
        page = rows.table.query(**kwargs)
        for item in page.get("Items", ()):
            if read >= MAX_FILE_ROWS:
                exact = False
                break
            read += 1
            status = str(item.get("status") or "")
            if item.get("asset_update_error"):
                update_failed += 1
            if status in counts:
                counts[status] += 1
            if status == state.COPIED:
                copied_bytes += int(item.get("size") or 0)
            if status == state.SKIPPED:
                reason = str(item.get("skip_reason") or "unknown")
                skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
        last = page.get("LastEvaluatedKey")
        if not last:
            break
        kwargs["ExclusiveStartKey"] = last
    return {
        "counts": counts,
        "bytes": copied_bytes,
        "assetUpdateFailed": update_failed,
        "skipReasons": skip_reasons,
        "read": read,
        "exact": exact,
    }


def _open_copies(rows: state.Rows) -> int:
    return sum(
        1
        for row in rows.query(state.COPY_PREFIX, limit=MAX_COPY_ROWS)
        if row.get("status") == "running"
    )


def collect(
    rows: state.Rows,
    settings: Any,
    *,
    now: datetime,
    monotonic: float = 0.0,
    cache: dict[str, tuple[float, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The answer to ``{"action": "stats"}``. ``cache`` is the caller's (the worker's), so
    one container reuses an answer for :data:`CACHE_SECONDS` and a test never sees another's."""
    cached = cache.get(rows.pk) if cache is not None else None
    if cached is not None and monotonic - cached[0] < CACHE_SECONDS:
        return cached[1]

    files = _count_files(rows)
    counts: Mapping[str, int] = files["counts"]
    stream = rows.stream() or {}
    copies: dict[str, Any] = {
        "copied": counts[state.COPIED],
        "waiting": counts[state.QUEUED],
        "failed": counts[state.FAILED],
        "bytesCopied": files["bytes"],
    }
    if stream.get("last_hint_at"):
        copies["lastEventAt"] = stream["last_hint_at"]
    if stream.get("last_full_check_at"):
        copies["lastFullCheckAt"] = stream["last_full_check_at"]
    result: dict[str, Any] = {
        "copies": copies,
        "files": {
            "tracked": sum(counts.values()),
            "removedAtSource": counts[state.REMOVED],
            "skipped": counts[state.SKIPPED],
            "skipReasons": files["skipReasons"],
            "assetUpdateFailed": files["assetUpdateFailed"],
            "exact": files["exact"],
        },
        "openCopies": _open_copies(rows),
        "listing": {
            "running": len(rows.listings()),
            "lastCountAt": stream.get("last_count_at"),
            "firstCopyAt": stream.get("first_copy_at"),
            "fullSyncSchedule": getattr(settings, "full_sync_schedule", None),
        },
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
    }
    if cache is not None:
        cache[rows.pk] = (monotonic, result)
    return result
