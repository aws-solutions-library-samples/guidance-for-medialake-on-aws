"""Doing what :func:`~.decide.decide` says about one object.

The listing, the hints, the failure list's retry and a copy that found its object changed
all end here, so an object is judged by one rule whichever way it was met. The rule rests on
the ``FILE#`` row (see :mod:`.state`): an object whose current version is already copied is
left, a new version is queued again at the same key, and an object the store no longer has is
marked removed and its asset told (:mod:`.report_run`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import syncjob
from .decide import (
    COPY_NEW,
    COPY_VERSION,
    COPYING,
    NOTHING,
    REMOVED_AT_SOURCE,
    RESTORED,
    SAME_BYTES,
    SKIPPED,
    Decision,
    decide,
    is_stale,
)
from .settings import Settings
from .state import COPIED, QUEUED, REMOVED, Rows, file_id_of, now_iso
from .state import SKIPPED as SKIPPED_STATUS
from .store import ObjectFacts, ObjectStore

#: The most stale queued objects one scheduled check queues again.
REQUEUE_PER_CHECK = 50


@dataclass
class Ctx:
    """What one invocation works with: the rows, the store, the settings and the queues."""

    rows: Rows
    store: ObjectStore
    settings: Settings
    #: ``send_copy(message, delay_seconds)``: put one copy on the copy function's queue.
    send_copy: Callable[[dict[str, Any], int], None]
    #: ``send_report(message, delay_seconds)``: put one facts report on the report queue.
    send_report: Callable[[dict[str, Any], int], None] | None = None
    connector_id: str = ""
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


def request_report(ctx: Ctx, file_id: str, delay: int = 0) -> None:
    """Ask the report function to look for the asset soon. The ``FACTS#`` marker and the
    scheduled check still report it if this message is lost or cannot be sent."""
    if ctx.send_report is None:
        return
    try:
        ctx.send_report({"fileId": file_id, "attempt": 0}, delay)
    except Exception:
        return


def consider(
    ctx: Ctx,
    name: str,
    facts: ObjectFacts | None,
    *,
    force: bool = False,
    sync_id: str | None = None,
    retry_key: str | None = None,
    scan: str | None = None,
) -> Decision:
    """Decide and do. ``facts`` is what the store says about ``name`` now (``None``: not
    there). ``scan`` is the listing that saw the object, noted on its row."""
    file_id = file_id_of(name)
    row = ctx.rows.file(file_id)
    decision = decide(
        row,
        facts,
        name=name,
        name_filter=ctx.settings.name_filter,
        now=ctx.now(),
        force=force,
    )
    action = decision.action
    if action in COPYING and facts is not None:
        enqueue(
            ctx,
            file_id,
            facts,
            row,
            update=action == COPY_VERSION,
            sync_id=sync_id,
            retry_key=retry_key,
            scan=scan,
        )
    elif action == SKIPPED and facts is not None:
        mark_skipped(ctx, file_id, facts, row, scan=scan)
    elif action == REMOVED_AT_SOURCE:
        mark_removed(ctx, name, row)
    elif action == RESTORED:
        ctx.rows.update_file(
            file_id,
            {"status": COPIED, **({"seen_scan": scan} if scan else {})},
            removes=("removed_at",),
        )
        ctx.rows.mark_facts(file_id, ctx.now())
        request_report(ctx, file_id)
    elif action == SAME_BYTES and facts is not None:
        adopt_version(ctx, file_id, facts, scan=scan)
    elif scan and row is not None and facts is not None and row.get("seen_scan") != scan:
        ctx.rows.update_file(file_id, {"seen_scan": scan})
    return decision


def adopt_version(
    ctx: Ctx,
    file_id: str,
    facts: ObjectFacts,
    *,
    scan: str | None = None,
) -> None:
    """The store gave the object a new version whose bytes are the copy's own (E48): copy
    nothing, record the new version as the copied one, and have the asset told (its Original
    location carries the version; a removed object is back)."""
    ctx.rows.update_file(
        file_id,
        {
            "status": COPIED,
            "version_id": facts.version,
            "copied_version_id": facts.version,
            **({"modified_at": facts.modified} if facts.modified else {}),
            **({"seen_scan": scan} if scan else {}),
        },
        removes=("removed_at",),
    )
    ctx.rows.mark_facts(file_id, ctx.now())
    request_report(ctx, file_id)


def enqueue(
    ctx: Ctx,
    file_id: str,
    facts: ObjectFacts,
    row: dict[str, Any] | None,
    *,
    update: bool,
    sync_id: str | None,
    retry_key: str | None,
    scan: str | None = None,
) -> None:
    """Record the object as queued, then queue its copy (in that order, so a copy that ends
    at once is never overwritten by the record of its queueing). The copy's key is the
    object's name."""
    name = facts.name
    ctx.rows.update_file(
        file_id,
        {
            "status": QUEUED,
            "name": name,
            "key": name,
            "size": facts.size,
            "version_id": facts.version,
            "queued_version_id": facts.version,
            "queued_at": now_iso(ctx.now()),
            "attempts": 0,
            **({"modified_at": facts.modified} if facts.modified else {}),
            **({"seen_scan": scan} if scan else {}),
        },
        removes=("error", "failed_version_id", "removed_at"),
    )
    message: dict[str, Any] = {
        "fileId": file_id,
        "name": name,
        "versionId": facts.version,
        "key": name,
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


def mark_skipped(
    ctx: Ctx,
    file_id: str,
    facts: ObjectFacts,
    row: dict[str, Any] | None,
    *,
    scan: str | None = None,
) -> None:
    """The store named why this version cannot be copied: remember it (so it is counted and
    shown, and not looked at again until the version changes). Nothing is queued."""
    if (
        row is not None
        and row.get("status") == SKIPPED_STATUS
        and row.get("skipped_version_id") == facts.version
    ):
        if scan and row.get("seen_scan") != scan:
            ctx.rows.update_file(file_id, {"seen_scan": scan})
        return
    ctx.rows.update_file(
        file_id,
        {
            "status": SKIPPED_STATUS,
            "name": facts.name,
            "key": facts.name,
            "size": facts.size,
            "version_id": facts.version,
            "skipped_version_id": facts.version,
            "skip_reason": facts.skip_reason,
            "skipped_at": now_iso(ctx.now()),
            **({"seen_scan": scan} if scan else {}),
        },
        removes=("error", "failed_version_id", "removed_at", "queued_version_id", "queued_at"),
    )


def mark_removed(ctx: Ctx, name: str, row: dict[str, Any] | None) -> str:
    """The store no longer has the object: remember it, and have its asset told when it has
    one."""
    if row is None or row.get("status") == REMOVED:
        return NOTHING
    file_id = file_id_of(name)
    ctx.rows.update_file(file_id, {"status": REMOVED, "removed_at": now_iso(ctx.now())})
    if row.get("copied_version_id"):
        ctx.rows.mark_facts(file_id, ctx.now())
        request_report(ctx, file_id)
    return REMOVED_AT_SOURCE


def requeue_stale(ctx: Ctx, limit: int = REQUEUE_PER_CHECK) -> dict[str, int]:
    """Queue again the objects left ``queued`` for longer than the stale limit (their copy
    message was lost), oldest first, at most ``limit`` a call. An object whose copy the
    ledger shows running is left alone (a large object is worked on for hours). ``failed``
    objects stay parked. Re-queuing restarts the object's ``queued_at``."""
    now = ctx.now()
    requeued = busy = 0
    for row in ctx.rows.queued_files():
        if requeued >= limit:
            break
        if not is_stale(row, now):
            continue
        file_id = str(row.get("file_id") or str(row.get("SK", ""))[len("FILE#") :])
        version = str(row.get("queued_version_id") or row.get("version_id") or "")
        name = str(row.get("name") or "")
        if not version or not name:
            continue
        if ctx.rows.open_copy(file_id, version):
            busy += 1
            continue
        facts = ObjectFacts(name=name, version=version, size=int(row.get("size") or 0))
        enqueue(
            ctx,
            file_id,
            facts,
            row,
            update=bool(row.get("copied_version_id")),
            sync_id=None,
            retry_key=None,
        )
        requeued += 1
    return {"requeued": requeued, "busy": busy}


__all__ = [
    "COPY_NEW",
    "REQUEUE_PER_CHECK",
    "Ctx",
    "adopt_version",
    "consider",
    "enqueue",
    "mark_removed",
    "request_report",
    "requeue_stale",
]
