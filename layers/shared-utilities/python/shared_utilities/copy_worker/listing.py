"""The resumable listing of the bucket: ``count`` and ``copy`` (design 4.9).

A listing is a job (``LIST#{jobId}``) whose place is saved after every page of the store's
listing, so it resumes after a stop: the run ends a minute before its Lambda would, saves
its place and starts the next run itself, and the tick starts any listing whose row went
quiet. Two modes:

* ``count``: list the bucket and report the objects (and their bytes) that pass the
  patterns. Nothing is copied and no object row is written, so a later ``copy`` still sees
  every object as new.
* ``copy``: judge every listed object with the one rule (:func:`~.objects.consider`), so an
  object the catalog lacks is queued, a changed one is queued as a new version and one
  already copied is left alone. Each object seen is stamped with the listing's id. When
  the listing ends, a second pass looks at every row the listing did not see, asks the
  store about it and reports it removed when the store says it is gone (a row the store
  still has is judged like any other).

Who starts a listing: the platform's sync (``mode`` from its request), the tick's scheduled
full check, and a resume after a pause. A sync listing also forces a copy of a version that
failed before; a scheduled one leaves failed objects parked.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from . import syncjob
from .decide import COPYING, IGNORED, NOTHING, SAME_BYTES, SKIPPED
from .errors import SignInLost
from .objects import Ctx, consider
from .patterns import matches_filter
from .state import FILE_PREFIX, LIST_PREFIX, REMOVED, now_iso

logger = logging.getLogger(__name__)

MODE_COUNT = "count"
MODE_COPY = "copy"
KIND_SYNC = "sync"
KIND_SCHEDULED = "scheduled"
KIND_RESUME = "resume"

PHASE_LIST = "list"
PHASE_SWEEP = "sweep"

#: A run stops this long before its Lambda would, to save its place and start the next.
STOP_MARGIN_SECONDS = 60
#: The most failures kept for the next report (the platform takes 1,000 per report).
MAX_FAILURES_PER_REPORT = 500
#: Rows read per page of the pass that looks for removed objects.
SWEEP_PAGE = 100


def passes(name: str, settings: Any) -> bool:
    """Whether a listed name is one the connector copies: not a folder marker, and it passes
    the patterns."""
    return not name.endswith("/") and matches_filter(name, settings.name_filter)


def start_job(ctx: Ctx, mode: str, kind: str, *, sync_id: str | None = None) -> str:
    """Save a listing and answer its id. Nothing runs until :func:`run_job`."""
    job_id = uuid.uuid4().hex
    ctx.rows.save_listing(
        job_id,
        {
            "mode": mode,
            "kind": kind,
            "phase": PHASE_LIST,
            "token": None,
            "sweep_after": None,
            "started_at": now_iso(ctx.now()),
            "updated_at": now_iso(ctx.now()),
            **({"sync_id": sync_id} if sync_id else {}),
        },
    )
    return job_id


def run_job(
    ctx: Ctx,
    platform: Any,
    job_id: str,
    remaining_seconds: Callable[[], float],
    continue_with: Callable[[str], None],
) -> dict[str, Any]:
    """Run (or resume) the listing ``job_id`` until it ends or time runs short.

    Answers ``{"done": True, ...}`` when it ended and its row is gone, ``{"continued": True}``
    when it saved its place and asked for another run.
    """
    job = ctx.rows.listing(job_id)
    if job is None:
        return {"done": True, "missing": True}
    sync_id = job.get("sync_id")
    mode = str(job.get("mode") or MODE_COPY)
    kind = str(job.get("kind") or KIND_SYNC)
    force = kind == KIND_SYNC
    phase = str(job.get("phase") or PHASE_LIST)
    token: str | None = job.get("token")
    sweep_after: str | None = job.get("sweep_after")
    failures: list[dict[str, str]] = []
    totals = {"scanned": 0, "enqueued": 0, "skipped": 0, "errors": 0}

    def persist() -> None:
        ctx.rows.save_listing(
            job_id,
            {
                "phase": phase,
                "token": token,
                "sweep_after": sweep_after,
                "updated_at": now_iso(ctx.now()),
            },
        )

    def report_running() -> None:
        if not sync_id:
            return
        row = ctx.rows.sync_job(str(sync_id)) or {}
        try:
            platform.report_sync(
                str(sync_id),
                status="running",
                stats=syncjob.stats_of(row),
                failures=failures[:MAX_FAILURES_PER_REPORT] or None,
            )
            failures.clear()
        except Exception as exc:
            logger.warning(
                "Sync report failed",
                extra={"sync_id": sync_id, "error_type": type(exc).__name__},
            )

    def stopped() -> bool:
        if ctx.rows.closing(ctx.now()):
            # The connector is being deleted: stop before writing anything more.
            ctx.rows.delete(f"{LIST_PREFIX}{job_id}")
            return True
        return False

    def out_of_time() -> bool:
        return remaining_seconds() < STOP_MARGIN_SECONDS

    while phase == PHASE_LIST:
        if stopped():
            return {"stopped": "closing"}
        try:
            items, following = ctx.store.list_page(token)
        except SignInLost:
            persist()
            raise
        counts = {"scanned": 0, "skipped": 0, "errors": 0, "enqueued": 0, "bytes": 0}
        for facts in items:
            name = facts.name
            try:
                if mode == MODE_COUNT:
                    if passes(name, ctx.settings) and not facts.skip_reason:
                        counts["scanned"] += 1
                        counts["bytes"] += facts.size
                    else:
                        counts["skipped"] += 1
                    continue
                decision = consider(ctx, name, facts, force=force, sync_id=sync_id, scan=job_id)
            except SignInLost:
                persist()
                raise
            except Exception as exc:
                counts["errors"] += 1
                failures.append(
                    {"key": name[:1024], "reason": f"Could not be queued ({type(exc).__name__})"}
                )
                logger.warning("Object not queued", extra={"error_type": type(exc).__name__})
                continue
            if decision.action in COPYING:
                counts["scanned"] += 1
                counts["bytes"] += facts.size
                counts["enqueued"] += 1
            elif decision.action in (IGNORED, SKIPPED):
                counts["skipped"] += 1
            else:
                counts["scanned"] += 1
                counts["bytes"] += facts.size
                if decision.action in (NOTHING, SAME_BYTES):
                    counts["skipped"] += 1  # nothing to copy: the copy is already right
        for key in ("scanned", "skipped", "errors", "enqueued"):
            totals[key] += counts[key]
        if sync_id:
            syncjob.add(
                ctx.rows,
                str(sync_id),
                scanned=counts["scanned"],
                skipped=counts["skipped"],
                errors=counts["errors"],
                bytes_scanned=counts["bytes"],
            )
        token = following
        if following is None:
            phase = PHASE_SWEEP if mode == MODE_COPY else "done"
        persist()
        report_running()
        if phase == PHASE_LIST and out_of_time():
            continue_with(job_id)
            return {"continued": True, **totals}

    while phase == PHASE_SWEEP:
        if stopped():
            return {"stopped": "closing"}
        rows, last = ctx.rows.page(FILE_PREFIX, after=sweep_after, limit=SWEEP_PAGE)
        for row in rows:
            name = str(row.get("name") or "")
            if not name or row.get("status") == REMOVED or row.get("seen_scan") == job_id:
                continue
            try:
                # The listing did not see it: ask the store before saying anything.
                consider(
                    ctx,
                    name,
                    ctx.store.describe(name),
                    force=force,
                    sync_id=sync_id,
                    scan=job_id,
                )
            except SignInLost:
                persist()
                raise
            except Exception as exc:
                totals["errors"] += 1
                failures.append(
                    {"key": name[:1024], "reason": f"Could not be checked ({type(exc).__name__})"}
                )
                if sync_id:
                    syncjob.add(ctx.rows, str(sync_id), errors=1)
        sweep_after = last
        if last is None:
            phase = "done"
        persist()
        report_running()
        if phase == PHASE_SWEEP and out_of_time():
            continue_with(job_id)
            return {"continued": True, **totals}

    ctx.rows.delete(f"{LIST_PREFIX}{job_id}")
    stamp = now_iso(ctx.now())
    if mode == MODE_COPY:
        stream = ctx.rows.stream() or {}
        sets: dict[str, Any] = {"last_full_check_at": stamp}
        if not stream.get("first_copy_at"):
            sets["first_copy_at"] = stamp
        ctx.rows.update_stream(sets, removes=("relist_due",))
    else:
        ctx.rows.update_stream({"last_count_at": stamp})
    if sync_id:
        report_running()
        syncjob.mark_listing_done(ctx.rows, str(sync_id))
        syncjob.try_finish(ctx.rows, platform, str(sync_id))
    return {"done": True, **totals}
