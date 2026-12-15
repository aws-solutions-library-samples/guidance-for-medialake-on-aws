"""What the connector does about one Box file: copy it, copy its new version, report a
rename, report that it is gone, or leave it.

The folder walk, the change list and the hooks queue all end here, so a file is judged by
one rule whichever way it was met. The rule rests on the ``FILE#`` row: a file whose
current Box version is already copied is skipped, a new version is queued again at the same
key, a name or path that moved is reported as a fact, and a file that left every watched
folder (trashed, deleted, moved out, now excluded by a pattern) is reported as removed.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import cleanup
import scope
import syncjob
from context import Ctx
from scope import Placed
from state import BASELINE, COPIED, FAILED, QUEUED, REMOVED, now_iso

# What a decision came to; the walk counts these.
ENQUEUED_NEW = "enqueued_new"
ENQUEUED_UPDATE = "enqueued_update"
SKIPPED = "skipped"
BASELINED = "baselined"
REMOVED_AT_SOURCE = "removed"
RESTORED = "restored"
IGNORED = "ignored"

#: A queued copy that has not ended after this long is queued again (its message was lost).
QUEUED_STALE_AFTER = timedelta(hours=1)
#: The most stale queued files one scheduled check queues again.
REQUEUE_PER_CHECK = 50


def _version_of(meta: dict[str, Any]) -> str | None:
    version = (meta.get("file_version") or {}).get("id")
    return str(version) if version else None


def _placement(ref: str, placed: Placed) -> dict[str, Any]:
    return {
        "source_ref": ref,
        "ancestors": list(placed.ancestors),
        "parent_id": placed.parent_id,
        "folder_path": placed.folder_path,
    }


def note_folders(ctx: Ctx, placed: Placed) -> None:
    """Note every folder above a file, once per invocation."""
    for folder_id in placed.ancestors:
        if folder_id not in ctx.seen_folders:
            ctx.rows.note_folder(folder_id)
            ctx.seen_folders.add(folder_id)


def _stale(row: dict[str, Any], now: datetime) -> bool:
    queued_at = row.get("queued_at")
    if not queued_at:
        return True
    try:
        then = datetime.fromisoformat(str(queued_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    return now - then >= QUEUED_STALE_AFTER


def sequence_of(meta: dict[str, Any]) -> int | None:
    """Box's ``sequence_id`` of an item snapshot: it grows by one on every change to the
    item, so it orders snapshots that arrive in any order. ``None`` when absent."""
    raw = meta.get("sequence_id")
    return int(raw) if isinstance(raw, (str, int)) and str(raw).isdigit() else None


def consider(
    ctx: Ctx,
    meta: dict[str, Any],
    placed: Placed,
    *,
    ref: str,
    baseline: bool = False,
    force: bool = False,
    sync_id: str | None = None,
    retry_key: str | None = None,
    seq: int | None = None,
) -> str:
    """Decide what the connector does about the Box file ``meta`` found at ``placed`` under
    the watched folder ``ref``. ``baseline`` records a file as already there without copying
    it (a folder watched with ``importExisting`` off); ``force`` queues a copy of a version
    that already failed (a sync, a retry); a copy already in flight is never queued twice."""
    file_id = str(meta["id"])
    if seq is not None:
        known = (ctx.rows.file(file_id) or {}).get("seq")
        if known is not None and seq <= int(known):
            return SKIPPED  # a snapshot older than one already applied
    outcome = _consider(ctx, meta, placed, ref, baseline, force, sync_id, retry_key)
    if seq is not None and outcome != IGNORED:
        ctx.rows.update_file(file_id, {"seq": seq})
    return outcome


def _consider(
    ctx: Ctx,
    meta: dict[str, Any],
    placed: Placed,
    ref: str,
    baseline: bool,
    force: bool,
    sync_id: str | None,
    retry_key: str | None,
) -> str:
    file_id = str(meta["id"])
    row = ctx.rows.file(file_id)
    if str(meta.get("item_status") or "active") != "active":
        return mark_removed(ctx, file_id, row)
    name = str(meta.get("name") or "")
    if not scope.matches_filter(placed.display_path(name), ctx.settings.name_filter):
        return mark_removed(ctx, file_id, row)
    version = _version_of(meta)
    if version is None:
        return IGNORED
    place = _placement(ref, placed)
    size = int(meta.get("size") or 0)
    note_folders(ctx, placed)

    if row is None:
        if baseline:
            ctx.rows.update_file(
                file_id,
                {
                    **place,
                    "status": BASELINE,
                    "name": name,
                    "size": size,
                    "version_id": version,
                    "baseline_version_id": version,
                },
            )
            return BASELINED
        return _enqueue(
            ctx, file_id, meta, version, row, place, sync_id=sync_id, retry_key=retry_key
        )

    outcome = SKIPPED
    sets: dict[str, Any] = {}
    if row.get("status") == REMOVED:
        outcome = RESTORED
        sets["status"] = COPIED if row.get("copied_version_id") else BASELINE
        ctx.rows.mark_facts(file_id, ctx.now())
    copied = row.get("copied_version_id")
    if copied == version or (row.get("status") == BASELINE and not copied):
        if row.get("status") == BASELINE and row.get("baseline_version_id") != version:
            # A file that was only recorded when the folder was watched changed since.
            return _enqueue(
                ctx, file_id, meta, version, row, place, sync_id=sync_id, retry_key=retry_key
            )
        if copied and (row.get("name") != name or row.get("folder_path") != placed.folder_path):
            ctx.rows.mark_facts(file_id, ctx.now())
        if row.get("source_ref") != ref or row.get("ancestors") != list(placed.ancestors):
            sets.update(place)
        if row.get("name") != name:
            sets["name"] = name
        if row.get("folder_path") != placed.folder_path:
            sets["folder_path"] = placed.folder_path
        if sets:
            ctx.rows.update_file(file_id, sets)
        return outcome
    pending = (
        row.get("status") == QUEUED
        and row.get("queued_version_id") == version
        and not _stale(row, ctx.now())
    )
    parked = row.get("status") == FAILED and row.get("failed_version_id") == version
    if pending or (parked and not force):
        return outcome
    return _enqueue(ctx, file_id, meta, version, row, place, sync_id=sync_id, retry_key=retry_key)


def _enqueue(
    ctx: Ctx,
    file_id: str,
    meta: dict[str, Any],
    version: str,
    row: dict[str, Any] | None,
    place: dict[str, Any],
    *,
    sync_id: str | None,
    retry_key: str | None,
) -> str:
    """Record the file as queued, then queue its copy (in that order, so a copy that ends
    at once is never overwritten by the record of its queueing)."""
    name = str(meta.get("name") or "")
    key = (row or {}).get("key") or scope.copy_key(ctx.settings.destination_prefix, file_id, name)
    update = bool((row or {}).get("copied_version_id"))
    ctx.rows.update_file(
        file_id,
        {
            **place,
            "status": QUEUED,
            "name": name,
            "size": int(meta.get("size") or 0),
            "version_id": version,
            "key": key,
            "queued_version_id": version,
            "queued_at": now_iso(ctx.now()),
            "attempts": 0,
        },
        removes=("error", "failed_version_id"),
    )
    message: dict[str, Any] = {
        "fileId": file_id,
        "versionId": version,
        "sourceRef": place["source_ref"],
        "key": key,
        "kind": "update" if update else "new",
        "attempt": 0,
    }
    if sync_id:
        message["syncId"] = sync_id
        if not retry_key:
            syncjob.add(ctx.rows, sync_id, outstanding=1, queued=1)
    if retry_key:
        message["retryKey"] = retry_key
    ctx.send_copy(message, 0)
    return ENQUEUED_UPDATE if update else ENQUEUED_NEW


def mark_removed(ctx: Ctx, file_id: str, row: dict[str, Any] | None) -> str:
    """The file is gone from Box or from every watched folder."""
    if row is None or row.get("status") == REMOVED:
        return IGNORED
    # A folder that is no longer watched keeps its assets: nothing is reported about them.
    if row.get("source_ref") not in ctx.watched:
        return IGNORED
    ctx.rows.update_file(file_id, {"status": REMOVED, "removed_at": now_iso(ctx.now())})
    if row.get("copied_version_id"):
        ctx.rows.mark_facts(file_id, ctx.now())
    return REMOVED_AT_SOURCE


def requeue_stale(ctx: Ctx, limit: int = REQUEUE_PER_CHECK) -> dict[str, int]:
    """Queue again the files left ``queued`` for longer than :data:`QUEUED_STALE_AFTER`
    (their copy message was lost), oldest first, at most ``limit`` a call. A file whose copy
    the ledger shows running is left alone (a large file is worked on for hours), and so is
    one no watched folder covers any more (the copy function releases it). ``failed`` files
    stay parked. Re-queuing restarts the file's ``queued_at``, so a file is queued again at
    most once an hour."""
    now = ctx.now()
    requeued = busy = 0
    for row in ctx.rows.queued_files():
        if requeued >= limit:
            break
        if not _stale(row, now):
            continue
        file_id = str(row.get("file_id") or str(row.get("SK", ""))[len("FILE#") :])
        version = str(row.get("queued_version_id") or row.get("version_id") or "")
        if not version or not cleanup.covered(row, ctx.watched):
            continue
        if ctx.rows.open_copy(file_id, version):
            busy += 1
            continue
        place = {
            "source_ref": row.get("source_ref"),
            "ancestors": list(row.get("ancestors") or ()),
            "parent_id": row.get("parent_id"),
            "folder_path": row.get("folder_path"),
        }
        meta = {"id": file_id, "name": row.get("name"), "size": row.get("size")}
        _enqueue(ctx, file_id, meta, version, row, place, sync_id=None, retry_key=None)
        requeued += 1
    return {"requeued": requeued, "busy": busy}
