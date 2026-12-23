"""The ``stats`` action: what the connector's page shows, from its own rows.

Read-only and bounded. Counts are taken by reading the file rows with a projection of
``status`` and ``size`` only, eventually consistent, at most :data:`MAX_FILE_ROWS` of them.
There are no running counters: a row changes state in several places (the walk, the change
list, the copy function, the release and the facts), the copy function runs concurrently
with the control worker, and a counter that misses one transition stays wrong until the
connector is deleted. A partition larger than the cap answers ``exact: false`` with the
counts of the rows read, and the page says so. The answer is kept for
:data:`CACHE_SECONDS` in the container, so a page that refreshes does not read again.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import box_webhooks
import scope
import state

#: The most file rows one answer reads (about 20 MB at the largest row size).
MAX_FILE_ROWS = 20_000
#: The most copy ledger rows read (the open copies are bounded by ``maxCopyRuns`` anyway).
MAX_COPY_ROWS = 500
#: How long an answer is reused by the container that made it.
CACHE_SECONDS = 20.0


def _count_files(rows: state.Rows) -> dict[str, Any]:
    from boto3.dynamodb.conditions import Key

    counts = {
        state.BASELINE: 0,
        state.QUEUED: 0,
        state.COPIED: 0,
        state.FAILED: 0,
        state.REMOVED: 0,
    }
    copied_bytes = 0
    update_failed = 0
    read = 0
    exact = True
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(rows.pk) & Key("SK").begins_with(state.FILE_PREFIX),
        "ProjectionExpression": "#st, #sz, copied_version_id, asset_update_error",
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
        last = page.get("LastEvaluatedKey")
        if not last:
            break
        kwargs["ExclusiveStartKey"] = last
    return {
        "counts": counts,
        "bytes": copied_bytes,
        "assetUpdateFailed": update_failed,
        "read": read,
        "exact": exact,
    }


def _open_copies(rows: state.Rows) -> int:
    return sum(
        1
        for row in rows.query(state.COPY_PREFIX, limit=MAX_COPY_ROWS)
        if row.get("status") == "running"
    )


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def _latest(values: list[Any]) -> str | None:
    stamps = [(parsed, str(v)) for v in values if (parsed := _parse(v)) is not None]
    return max(stamps)[1] if stamps else None


#: The most folder problems one answer lists.
MAX_PROBLEMS = 10


def _webhooks(
    rows: state.Rows,
    states: Mapping[str, Mapping[str, Any]],
    watched: Mapping[str, Any],
    webhook_mode: bool,
) -> dict[str, Any]:
    """The webhook numbers of the page. ``expected`` counts the watched folders that can have
    a Box webhook (the root cannot have one: a recursive root watch counts its top-level
    folders instead), ``active`` those whose row names one with no error. All zero in poll
    mode."""
    refs = box_webhooks.known_targets(states, watched) if webhook_mode else []
    row = rows.webhook_row() if webhook_mode else None
    active = box_webhooks.in_place(states, refs)
    problems = [
        {"folder": ref, "code": str(states[ref]["webhook_error"].get("code") or "")}
        for ref in refs
        if isinstance(states.get(ref, {}).get("webhook_error"), dict)
    ][:MAX_PROBLEMS]
    return {
        "mode": "webhook" if webhook_mode else "poll",
        "expected": len(refs),
        "active": active,
        "rootWatched": scope.ROOT_FOLDER_ID in watched,
        "state": (row or {}).get("state"),
        "lastNotificationAt": (row or {}).get("last_delivery_at"),
        "lastCheckedAt": (row or {}).get("checked_at"),
        # Why a root watch has no webhooks (more top-level folders than Box allows): changes
        # are then found by the check alone. ``None`` otherwise.
        "fallback": (row or {}).get("fallback"),
        "problems": problems,
    }


def _copies(
    rows: state.Rows, counts: Mapping[str, int], copied_bytes: int, last_walk: str | None
) -> dict[str, Any]:
    """The ``copies`` block every landing worker's ``stats`` answer has (design A.7): the
    worker's own file rows by state, the bytes copied, the time of the last event Box sent
    (a webhook delivery) and the last full check (a walk of the watched folders)."""
    copies: dict[str, Any] = {
        "copied": counts[state.COPIED],
        "waiting": counts[state.QUEUED],
        "failed": counts[state.FAILED],
        "bytesCopied": copied_bytes,
    }
    last_event = (rows.webhook_row() or {}).get("last_delivery_at")
    if last_event:
        copies["lastEventAt"] = last_event
    if last_walk:
        copies["lastFullCheckAt"] = last_walk
    return copies


def collect(
    rows: state.Rows,
    settings: Any,
    *,
    now: datetime,
    monotonic: float = 0.0,
    cache: dict[str, tuple[float, dict[str, Any]]] | None = None,
    webhook_mode: bool = False,
) -> dict[str, Any]:
    """The answer to ``{"action": "stats"}``. ``cache`` is the caller's (the worker's), so
    one container reuses an answer for :data:`CACHE_SECONDS` and a test never sees another's."""
    cached = cache.get(rows.pk) if cache is not None else None
    if cached is not None and monotonic - cached[0] < CACHE_SECONDS:
        return cached[1]

    files = _count_files(rows)
    counts: Mapping[str, int] = files["counts"]
    stream = rows.stream() or {}
    states = rows.source_states()
    watched = rows.watched()
    polled_at = stream.get("polled_at")
    polled = _parse(polled_at)
    last_walk = _latest(
        [s.get("last_walk_at") for s in states.values()] + [stream.get("full_sync_at")]
    )
    errors = [
        s["error"] for s in states.values() if isinstance(s.get("error"), dict) and s["error"]
    ]
    result: dict[str, Any] = {
        "copies": _copies(rows, counts, files["bytes"], last_walk),
        "files": {
            "tracked": sum(counts.values()),
            "copied": counts[state.COPIED],
            # Queued for a copy, or on its way: the copy function sets no other mark.
            "copying": counts[state.QUEUED],
            "failed": counts[state.FAILED],
            "removedAtSource": counts[state.REMOVED],
            "notCopied": counts[state.BASELINE],
            "bytesCopied": files["bytes"],
            # Files whose asset update gave up after 2 days (``asset_update_retry`` queues them).
            "assetUpdateFailed": files["assetUpdateFailed"],
            "exact": files["exact"],
        },
        "openCopies": _open_copies(rows),
        "changes": {
            "lastCheckedAt": polled_at,
            "behindSeconds": max(0, int((now - polled).total_seconds())) if polled else None,
            # How often the change list is read now: the safety check in webhook mode.
            "pollIntervalMinutes": (
                settings.reconcile_interval_minutes
                if webhook_mode
                else settings.poll_interval_minutes
            ),
            "lastError": errors[0] if errors else None,
        },
        "webhooks": _webhooks(rows, states, watched, webhook_mode),
        "lastFullWalkAt": last_walk,
        "watchedFolders": len(watched),
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
    }
    if cache is not None:
        cache[rows.pk] = (monotonic, result)
    return result
