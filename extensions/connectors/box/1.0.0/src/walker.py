"""The folder walk: list a watched folder's tree page by page and judge each file.

A walk is a job (``WALK#{jobId}``) whose cursor is saved after every page of 1,000 items,
so it resumes after a stop: the run ends a minute before its Lambda would, saves its
place and starts the next run itself, and the tick starts any walk whose rows went quiet.
The cursor holds a stack of folder ids (a depth-first walk keeps it small), the marker of
the page being read and where that folder sits.

Who starts a walk:

* ``observe`` (a folder was just watched): one folder, ``baseline`` when the folder
  was watched with ``importExisting`` off;
* ``sync`` (the platform's sync, one folder or all): every file is judged again, failed
  copies are queued again, and the platform's report follows the walk and its copies;
* a folder event (moved, renamed, restored) or an expired change-list position;
* the scheduled full sync.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

import files
import scope
import syncjob
from box_errors import BoxError, BoxGone, BoxNotFound, BoxSignInLost
from box_urls import is_file, is_folder
from context import Ctx
from scope import Placed
from state import WALK_PREFIX, now_iso

logger = logging.getLogger(__name__)

#: A run stops this long before its Lambda would, to save its place and start the next.
STOP_MARGIN_SECONDS = 60
#: The most folders waiting on the stack: a tree wider than this is refused, not truncated.
MAX_PENDING_FOLDERS = 20_000
#: The most failures kept for the next report (the platform takes 1,000 per report).
MAX_FAILURES_PER_REPORT = 500
FOLDER_FIELDS = "id,type,name,path_collection,item_status"

KIND_OBSERVE = "observe"
KIND_SYNC = "sync"
KIND_FOLDER = "folder"
KIND_RESYNC = "resync"
KIND_SCHEDULED = "scheduled"


def _placed_dict(placed: Placed) -> dict[str, Any]:
    return {
        "ancestors": list(placed.ancestors),
        "parent_id": placed.parent_id,
        "folder_path": placed.folder_path,
    }


def _placed(raw: dict[str, Any]) -> Placed:
    return Placed(
        ancestors=tuple(str(a) for a in raw.get("ancestors") or ()),
        parent_id=str(raw.get("parent_id") or ""),
        folder_path=str(raw.get("folder_path") or "/"),
    )


def start_job(
    ctx: Ctx,
    kind: str,
    folders: list[dict[str, Any]],
    *,
    sync_id: str | None = None,
) -> str:
    """Save a walk over ``folders`` (``{"ref", "folder", "baseline"?, "force"?}``) and answer
    its id. Nothing runs until :func:`run_job`."""
    job_id = uuid.uuid4().hex
    ctx.rows.save_walk(
        job_id,
        {
            "kind": kind,
            "queue": folders,
            "cursor": None,
            "started_at": now_iso(ctx.now()),
            "updated_at": now_iso(ctx.now()),
            **({"sync_id": sync_id} if sync_id else {}),
        },
    )
    return job_id


def _recursive(ctx: Ctx, ref: str) -> bool:
    row = ctx.watched.get(ref) or {}
    config = row.get("config")
    return not (isinstance(config, dict) and config.get("recursive") is False)


def run_job(
    ctx: Ctx,
    platform: Any,
    job_id: str,
    remaining_seconds: Callable[[], float],
    continue_with: Callable[[str], None],
) -> dict[str, Any]:
    """Run (or resume) the walk ``job_id`` until it ends or time runs short.

    Answers ``{"done": True, ...}`` when the walk ended and its row is gone,
    ``{"continued": True}`` when it saved its place and asked for another run.
    """
    job = ctx.rows.walk(job_id)
    if job is None:
        return {"done": True, "missing": True}
    sync_id = job.get("sync_id")
    kind = str(job.get("kind") or "")
    failures: list[dict[str, str]] = []
    queue: list[dict[str, Any]] = list(job.get("queue") or [])
    cursor: dict[str, Any] | None = job.get("cursor")
    totals = {"scanned": 0, "enqueued": 0, "skipped": 0, "errors": 0}

    def persist() -> None:
        ctx.rows.save_walk(
            job_id, {"queue": queue, "cursor": cursor, "updated_at": now_iso(ctx.now())}
        )

    def report_running() -> None:
        if not sync_id:
            return
        row = ctx.rows.sync_job(sync_id) or {}
        try:
            platform.report_sync(
                sync_id,
                status="running",
                stats=syncjob.stats_of(row),
                failures=failures[:MAX_FAILURES_PER_REPORT] or None,
            )
            failures.clear()
        except Exception as exc:  # noqa: BLE001 — the next page reports again
            logger.warning(
                "Sync report failed",
                extra={"sync_id": sync_id, "error_type": type(exc).__name__},
            )

    while cursor is not None or queue:
        if cursor is None:
            item = queue.pop(0)
            ref = str(item["ref"])
            if ref not in ctx.watched:
                continue  # unwatched since the walk was queued
            cursor = {
                "ref": ref,
                "stack": [str(item["folder"])],
                "marker": None,
                "current": None,
                "baseline": bool(item.get("baseline")),
                "force": bool(item.get("force")),
            }
        ref = str(cursor["ref"])
        recursive = _recursive(ctx, ref)
        stack: list[str] = cursor["stack"]
        while stack or cursor["current"] is not None:
            if cursor["current"] is None:
                folder_id = stack.pop()
                try:
                    meta = ctx.client.get_folder(folder_id, FOLDER_FIELDS)
                except (BoxNotFound, BoxGone):
                    totals["errors"] += 1
                    failures.append(
                        {"key": f"folder/{folder_id}", "reason": "The folder is not in Box"}
                    )
                    continue
                if str(meta.get("item_status") or "active") != "active":
                    continue
                here = scope.folder_placed(
                    str(meta["id"]), str(meta.get("name") or ""), meta.get("path_collection")
                )
                cursor["current"] = {"id": str(meta["id"]), "placed": _placed_dict(here)}
                cursor["marker"] = None
            if ctx.rows.closing(ctx.now()):
                # The connector is being deleted: stop before writing anything more.
                ctx.rows.delete(f"{WALK_PREFIX}{job_id}")
                return {"stopped": "closing"}
            current = cursor["current"]
            placed = _placed(current["placed"])
            try:
                entries, marker = ctx.client.list_folder_page(current["id"], cursor["marker"])
            except BoxSignInLost:
                persist()
                raise
            except (BoxNotFound, BoxGone):
                totals["errors"] += 1
                failures.append(
                    {"key": f"folder/{current['id']}", "reason": "The folder is not in Box"}
                )
                cursor["current"], cursor["marker"] = None, None
                continue
            counts = {"scanned": 0, "skipped": 0, "errors": 0}
            for entry in entries:
                if is_folder(entry):
                    if recursive:
                        stack.append(str(entry["id"]))
                    continue
                if not is_file(entry):
                    continue  # a web link: nothing to copy
                counts["scanned"] += 1
                try:
                    outcome = files.consider(
                        ctx,
                        entry,
                        placed,
                        ref=ref,
                        baseline=bool(cursor["baseline"]),
                        force=bool(cursor["force"]),
                        sync_id=sync_id,
                    )
                except BoxSignInLost:
                    persist()
                    raise
                except Exception as exc:  # noqa: BLE001 — one file never stops the walk
                    counts["errors"] += 1
                    failures.append(
                        {
                            "key": scope.copy_key(
                                ctx.settings.destination_prefix,
                                str(entry.get("id")),
                                str(entry.get("name") or ""),
                            ),
                            "reason": f"Could not be queued ({type(exc).__name__})",
                        }
                    )
                    logger.warning(
                        "File not queued",
                        extra={"file_id": entry.get("id"), "error_type": type(exc).__name__},
                    )
                    continue
                if outcome in (files.ENQUEUED_NEW, files.ENQUEUED_UPDATE):
                    totals["enqueued"] += 1
                else:
                    counts["skipped"] += 1
            if len(stack) > MAX_PENDING_FOLDERS:
                raise BoxError("The folder tree is too wide to walk.")
            totals["scanned"] += counts["scanned"]
            totals["skipped"] += counts["skipped"]
            totals["errors"] += counts["errors"]
            if sync_id:
                syncjob.add(
                    ctx.rows,
                    sync_id,
                    scanned=counts["scanned"],
                    skipped=counts["skipped"],
                    errors=counts["errors"],
                )
            if marker:
                cursor["marker"] = marker
            else:
                cursor["current"], cursor["marker"] = None, None
            persist()
            report_running()
            if remaining_seconds() < STOP_MARGIN_SECONDS and (stack or cursor["current"]):
                continue_with(job_id)
                return {"continued": True, **totals}
        _folder_walked(ctx, kind, ref)
        cursor = None
        persist()
        if remaining_seconds() < STOP_MARGIN_SECONDS and queue:
            continue_with(job_id)
            return {"continued": True, **totals}

    ctx.rows.delete(f"{WALK_PREFIX}{job_id}")
    if sync_id:
        report_running()
        syncjob.mark_walk_done(ctx.rows, sync_id)
        syncjob.try_finish(ctx.rows, platform, sync_id)
    return {"done": True, **totals}


def _folder_walked(ctx: Ctx, kind: str, ref: str) -> None:
    """Stamp a watched folder as walked: the first walk after it was watched ends the
    ``observe`` that the sources list shows as waiting."""
    stamp = now_iso(ctx.now())
    sets: dict[str, Any] = {"last_walk_at": stamp}
    if kind == KIND_OBSERVE:
        # The walk is the folder's first look at Box: its times are known from now, not from
        # the next check.
        sets.update({"initial_walk_at": stamp, "observed_at": stamp, "succeeded_at": stamp})
    ctx.rows.set_source_state(ref, sets)
