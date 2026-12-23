"""The change list: what happened in Box since the last tick, one call for every folder.

``GET /events?stream_type=changes`` is read from the saved position, up to the newest.
Box repeats events and delivers them out of order, so an event is never trusted for what
it says: it names a file or a folder, and the connector asks Box what that item is now
(:func:`look_up_file`, :func:`look_up_folder`) and judges that (:mod:`files`). Several
events about one item become one look-up.

A position older than Box keeps events (about 21 days) is answered with a fresh position
and a full walk of every watched folder, so nothing that happened in the gap is lost.

The same look-ups serve the hooks queue (:mod:`hooks`): a webhook is a hint to look.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import files
import scope
from box_api import ITEM_FIELDS, EventDeduper
from box_errors import (
    BoxBadRequest,
    BoxGone,
    BoxNotFound,
    BoxRateLimited,
    BoxServerError,
    BoxSignInLost,
)
from context import Ctx
from state import now_iso
from walker import FOLDER_FIELDS, KIND_FOLDER, KIND_RESYNC

logger = logging.getLogger(__name__)

#: The event types that can change what the connector copies or reports.
RELEVANT_EVENTS = frozenset(
    {
        "ITEM_CREATE",
        "ITEM_UPLOAD",
        "ITEM_COPY",
        "ITEM_MOVE",
        "ITEM_RENAME",
        "ITEM_TRASH",
        "ITEM_UNDELETE_VIA_TRASH",
        "ITEM_MAKE_CURRENT",
        "ITEM_SYNC",
        "DELETE",
    }
)
#: The most pages of 500 events one tick reads, and the time a tick keeps for what follows.
MAX_PAGES = 100
MIN_SECONDS_LEFT = 120
#: Failures that end the run so the same events are read again next tick.
_ABORTS = (BoxSignInLost, BoxRateLimited, BoxServerError)

#: ``start_walk(kind, folders)``: save a walk and have it run.
StartWalk = Callable[[str, list[dict[str, Any]]], str]


def look_up_file(ctx: Ctx, file_id: str) -> str:
    """Ask Box what ``file_id`` is now and judge it. The answer carries the item's
    ``sequence_id``, so it is held to the same rule as an event's snapshot: one no newer
    than what was already applied is skipped."""
    try:
        meta = ctx.client.get_file(file_id, ITEM_FIELDS)
    except (BoxNotFound, BoxGone):
        return files.mark_removed(ctx, file_id, ctx.rows.file(file_id))
    return _judge_file(ctx, meta, seq=files.sequence_of(meta))


def _judge_file(ctx: Ctx, meta: dict[str, Any], *, seq: int | None = None) -> str:
    """Judge a file snapshot (a Box answer or an event's ``source``): where it sits, and
    whether a watched folder covers it."""
    file_id = str(meta["id"])
    if str(meta.get("item_status") or "active") != "active":
        return files.consider(ctx, meta, scope.Placed((), "", "/"), ref="", seq=seq)
    placed = scope.placed_in(meta.get("path_collection"))
    ref = scope.covering_ref(placed, ctx.watched)
    if ref is None:
        outcome = files.mark_removed(ctx, file_id, ctx.rows.file(file_id))
        if seq is not None and outcome != files.IGNORED:
            ctx.rows.update_file(file_id, {"seq": seq})
        return outcome
    return files.consider(ctx, meta, placed, ref=ref, seq=seq)


def _usable_file_snapshot(source: dict[str, Any]) -> bool:
    """An event's ``source`` can be applied without asking Box: it has the sequence that
    orders it and what the decision reads."""
    if files.sequence_of(source) is None or not source.get("name"):
        return False
    status = source.get("item_status")
    if status not in ("active", "trashed", "deleted"):
        return False
    if status != "active":
        return True
    return bool((source.get("file_version") or {}).get("id")) and isinstance(
        source.get("path_collection"), dict
    )


def _folder_ref(ctx: Ctx, folder_id: str, placed: scope.Placed) -> str | None:
    """The watched folder whose walk covers ``folder_id``'s files, or ``None``."""
    if folder_id in ctx.watched:
        return folder_id
    ref = scope.covering_ref(placed, ctx.watched)
    if ref is None or (ctx.watched[ref].get("config") or {}).get("recursive") is False:
        return None
    return ref


def look_up_folder(
    ctx: Ctx, folder_id: str, start_walk: StartWalk, snapshot: dict[str, Any] | None = None
) -> str:
    """Ask Box what ``folder_id`` is now. In a watched folder: walk it (new files, moved
    files, renamed paths). Gone, trashed or moved out of every watched folder: the files
    under it that the connector has met are removed."""
    if (
        snapshot is not None
        and snapshot.get("item_status") in ("active", "trashed", "deleted")
        and isinstance(snapshot.get("path_collection"), dict)
    ):
        meta = snapshot  # the event carries the folder as it is: no GET
    else:
        try:
            meta = ctx.client.get_folder(folder_id, FOLDER_FIELDS)
        except (BoxNotFound, BoxGone):
            return _folder_gone(ctx, folder_id)
    if str(meta.get("item_status") or "active") != "active":
        return _folder_gone(ctx, folder_id)
    placed = scope.placed_in(meta.get("path_collection"))
    ref = _folder_ref(ctx, folder_id, placed)
    if ref is None:
        return _folder_gone(ctx, folder_id)
    start_walk(KIND_FOLDER, [{"ref": ref, "folder": folder_id}])
    return "walk"


def _folder_gone(ctx: Ctx, folder_id: str) -> str:
    if not ctx.rows.has_folder(folder_id):
        return files.IGNORED  # nothing the connector met is under it
    removed = 0
    for row in ctx.rows.files_under(folder_id):
        if files.mark_removed(ctx, str(row["file_id"]), row) == files.REMOVED_AT_SOURCE:
            removed += 1
    return files.REMOVED_AT_SOURCE if removed else files.IGNORED


def _items(
    events: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any] | None], dict[str, dict[str, Any] | None]]:
    """The files and folders the relevant events name, each once, in the order met, with
    the newest snapshot of each: the one with the highest ``sequence_id`` (a burst lists
    its events out of order). ``None`` when no event carried a usable snapshot."""
    found: dict[str, dict[str, dict[str, Any] | None]] = {"file": {}, "folder": {}}
    for event in events:
        if event.get("event_type") not in RELEVANT_EVENTS:
            continue
        source = event.get("source")
        if not isinstance(source, dict) or not source.get("id"):
            continue
        kind = source.get("type")
        if kind not in found:
            continue
        item_id = str(source["id"])
        group = found[kind]
        seq = files.sequence_of(source)
        current = group.get(item_id, ...)
        if current is ...:
            group[item_id] = source if seq is not None else None
        elif seq is not None and (current is None or seq > (files.sequence_of(current) or -1)):
            group[item_id] = source
    return found["file"], found["folder"]


def _apply(ctx: Ctx, events: list[dict[str, Any]], start_walk: StartWalk) -> dict[str, int]:
    file_snapshots, folder_snapshots = _items(events)
    counts = {
        "events": len(events),
        "files": len(file_snapshots),
        "folders": len(folder_snapshots),
        "errors": 0,
    }
    for file_id, snapshot in file_snapshots.items():
        try:
            if snapshot is not None and _usable_file_snapshot(snapshot):
                _judge_file(ctx, snapshot, seq=files.sequence_of(snapshot))
            else:
                look_up_file(ctx, file_id)
        except _ABORTS:
            raise
        except Exception as exc:  # noqa: BLE001 — one file never stops the rest
            counts["errors"] += 1
            logger.warning(
                "Change not applied",
                extra={"file_id": file_id, "error_type": type(exc).__name__},
            )
    for folder_id, snapshot in folder_snapshots.items():
        try:
            look_up_folder(ctx, folder_id, start_walk, snapshot)
        except _ABORTS:
            raise
        except Exception as exc:  # noqa: BLE001
            counts["errors"] += 1
            logger.warning(
                "Folder change not applied",
                extra={"folder_id": folder_id, "error_type": type(exc).__name__},
            )
    return counts


def run(
    ctx: Ctx,
    start_walk: StartWalk,
    remaining_seconds: Callable[[], float],
    *,
    max_pages: int = MAX_PAGES,
) -> dict[str, Any]:
    """One tick's read of the change list, a page at a time: each page is applied and its
    position saved before the next is read, so a run that stops resumes where it ended."""
    stream = ctx.rows.stream() or {}
    position = stream.get("position")
    if not position:
        # First tick: follow from now. A folder watched before this has its own walk.
        page = ctx.client.get_events("now")
        ctx.rows.update_stream({"position": page.next_stream_position, "polled_at": _now(ctx)})
        return {"started": True}
    totals = {"events": 0, "files": 0, "folders": 0, "errors": 0, "pages": 0}
    deduper = EventDeduper()
    for _ in range(max_pages):
        try:
            page = ctx.client.get_events(str(position))
        except (BoxGone, BoxBadRequest):
            # The position is older than Box keeps events: take a fresh one, then walk
            # everything, so a change in the gap is found by the walk.
            fresh = ctx.client.get_events("now")
            ctx.rows.update_stream({"position": fresh.next_stream_position, "polled_at": _now(ctx)})
            folders = [{"ref": ref, "folder": ref} for ref in ctx.watched]
            if folders:
                start_walk(KIND_RESYNC, folders)
            logger.warning("Change list position expired; full walk started")
            return {"expired": True, "walking": len(folders)}
        counts = _apply(ctx, deduper.fresh(page.events), start_walk)
        for name, value in counts.items():
            totals[name] += value
        totals["pages"] += 1
        position = page.next_stream_position
        ctx.rows.update_stream({"position": position, "polled_at": _now(ctx)})
        if page.chunk_size == 0 or not page.events or remaining_seconds() < MIN_SECONDS_LEFT:
            break
    return totals


def _now(ctx: Ctx) -> str:
    return now_iso(ctx.now())
