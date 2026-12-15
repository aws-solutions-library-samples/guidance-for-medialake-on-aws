"""Run a bounded slice of a saved-match backfill. No AWS imports: the ports are injected.

queue message {tenant_id, owner_ref, backfill_id}
    │
    ▼
read the job row ── gone, replaced or finished ──► stop, emit nothing
    │
    ▼
read the saved match, compile its rule ── deleted or replaced ──► cancel the job
    │
    ▼
loop:  scan a page ─► publish its SavedMatchHit events ─► record them in the match state
    │                                                      ─► move the checkpoint
    │                                                         (conditional on the job)
    ├── page not full ──► completing ─► SavedMatchBackfillCompleted ─► completed
    └── slice used up ──► send the next message
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from domain.saved_match import SavedMatchRecord
from domain.saved_match_backfill import (
    PAGE_SIZE,
    TERMINAL_STATES,
    BackfillJob,
    BackfillState,
    BackfillStore,
    ContentScan,
    completed_event,
    hit_events,
)

#: Pages one message reads before it sends the next. With a page of 500 that is 10,000
#: documents, a few seconds of reading and 100 PutEvents calls.
PAGES_PER_SLICE = 20


class Outcome(StrEnum):
    #: The slice ended and the next message was sent.
    CONTINUED = "continued"
    #: Every document was read and the completion was published.
    COMPLETED = "completed"
    #: The row is another job now, or this job's write lost to another worker. Nothing emitted.
    SUPERSEDED = "superseded"
    #: The saved match was deleted or replaced; the job was cancelled.
    CANCELLED = "cancelled"
    #: The rule can no longer be compiled; the job failed.
    FAILED = "failed"
    #: The job was already in a terminal state.
    FINISHED = "finished"


class PublishFailed(RuntimeError):
    """The bus rejected some events. The page is read again, so none is lost."""


class InvalidRule(ValueError):
    """The stored rule does not validate or compile any more."""


class Ports(Protocol):
    store: BackfillStore
    scan: ContentScan

    def saved_match(self, tenant_id: str, owner_ref: str) -> SavedMatchRecord | None: ...

    def compile(self, record: SavedMatchRecord) -> dict[str, Any]: ...

    def publish(self, events: Sequence[Any]) -> None:
        """Publish ``events``. Raise :class:`PublishFailed` unless the bus took all of them."""
        ...

    def record_matches(self, job: BackfillJob, documents: Sequence[tuple[str, int]]) -> None:
        """Record that each ``(document_id, doc_seq)`` satisfies the job's saved match.

        A document the match worker has evaluated at a higher ``docSeq`` is left alone: that
        evaluation is newer than the backfill's read.
        """
        ...

    def enqueue(self, job: BackfillJob) -> None: ...


@dataclass(frozen=True)
class Slice:
    outcome: Outcome
    job: BackfillJob | None = None


def _current(ports: Ports, job: BackfillJob) -> BackfillJob | None:
    """``job`` as the table holds it now, or ``None`` when it is no longer this job."""
    row = ports.store.get(job.tenant_id, job.owner_ref)
    if row is None or row.backfill_id != job.backfill_id:
        return None
    return row


def _finish(ports: Ports, job: BackfillJob) -> Slice:
    """Publish the completion once every document is read.

    ``completing`` is written first and the completion published second, so a job replaced
    before this point never emits one. A worker killed after ``completing`` resumes here and
    publishes it again, which the owner tolerates (it sets the rule ready twice).
    """
    if job.state == BackfillState.RUNNING:
        moved = ports.store.transition(job, BackfillState.COMPLETING)
        if moved is None:
            return Slice(Outcome.SUPERSEDED)
        job = moved
    row = _current(ports, job)
    if row is None or row.state != BackfillState.COMPLETING:
        return Slice(Outcome.SUPERSEDED)
    ports.publish([completed_event(row)])
    done = ports.store.transition(row, BackfillState.COMPLETED)
    return Slice(Outcome.COMPLETED, done or row)


def run_slice(
    ports: Ports,
    tenant_id: str,
    owner_ref: str,
    backfill_id: str,
    *,
    max_pages: int = PAGES_PER_SLICE,
    page_size: int = PAGE_SIZE,
    time_left: Callable[[], bool] = lambda: True,
) -> Slice:
    """Do one slice of the job named by a message.

    Raises:
        PublishFailed: events were rejected. The checkpoint did not move, so a retry of the
            message reads the same page again.
        Exception: whatever the scan or the table raised. The message is retried.
    """
    job = ports.store.get(tenant_id, owner_ref)
    if job is None or job.backfill_id != backfill_id:
        return Slice(Outcome.SUPERSEDED)
    if job.state in TERMINAL_STATES:
        return Slice(Outcome.FINISHED, job)
    if job.state == BackfillState.COMPLETING:
        return _finish(ports, job)

    record = ports.saved_match(tenant_id, owner_ref)
    if record is None:
        ports.store.transition(job, BackfillState.CANCELLED, reason="saved match deleted")
        return Slice(Outcome.CANCELLED, job)
    if record.saved_match_version != job.saved_match_version:
        ports.store.transition(
            job,
            BackfillState.CANCELLED,
            reason=f"saved match is at version {record.saved_match_version}",
        )
        return Slice(Outcome.CANCELLED, job)
    try:
        query = ports.compile(record)
    except InvalidRule as exc:
        failed = ports.store.transition(job, BackfillState.FAILED, reason=f"invalid rule: {exc}")
        return Slice(Outcome.FAILED, failed or job)

    first = True
    for _ in range(max_pages):
        if not first:
            row = _current(ports, job)
            if row is None or row.state != BackfillState.RUNNING:
                return Slice(Outcome.SUPERSEDED)
            job = row
        first = False
        page = ports.scan.page(
            job.tenant_id,
            job.target,
            query,
            after=job.after,
            pit_id=job.pit_id,
            size=page_size,
        )
        events = hit_events(job, page.documents)
        if events:
            ports.publish(events)
        # Record each hit in the match worker's per-document state, after the events are
        # accepted and before the checkpoint moves: a later event for the document then finds
        # the match already held (no second hit) and emits a miss when it stops matching. A
        # failure here fails the slice and the page is read again; a repeated hit is harmless.
        if events:
            ports.record_matches(job, [(e.document_id, e.docSeq) for e in events])
        moved = ports.store.checkpoint(job, after=page.after, pit_id=page.pit_id, hits=len(events))
        if moved is None:
            return Slice(Outcome.SUPERSEDED)
        job = moved
        if page.last:
            ports.scan.close(page.pit_id)
            return _finish(ports, job)
        if not time_left():
            break
    ports.enqueue(job)
    return Slice(Outcome.CONTINUED, job)
