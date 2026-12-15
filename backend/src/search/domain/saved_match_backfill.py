"""A saved-match backfill job: the row, its states and the events it emits. Pure, no AWS imports.

A backfill streams the documents that already match a saved match to its owner, so a rule
saved today finds what was indexed yesterday. It is one job per saved match (``ownerRef``):

    running ──► completing ──► completed
       │
       ├──► failed        a permanent error, or a transient one that kept failing
       └──► cancelled     the saved match was deleted, or replaced by a newer version

A newer registration, or a retry through the route, replaces the job row with a new
``backfill_id``. Every write of a worker is conditional on its own ``backfill_id``, so a
superseded worker can neither move the checkpoint nor finish. It never emits
``SavedMatchBackfillCompleted``.

The **checkpoint** is the last ``doc_id`` the job has emitted (the scan sorts on ``doc_id``,
which is unique in a content index) and the ``hit_count`` up to it. It moves only after a
page's events have been accepted by the bus, so a worker killed in between re-emits that page
on resume: delivery is at least once, and Collections applies hits last-writer-wins on
``docSeq`` so a repeat is harmless. The count moves with the checkpoint, so a replayed page is
not counted twice.

**Per-document match state (T1.6).** The backfill keeps no per-document state of its own. After
a page's hits are accepted and before the checkpoint moves, ``run_slice`` records each hit in
the match worker's state (``infra/saved_match_state.record_match``), so a later document event
does not emit the hit again and a later miss is emitted when the document stops matching.
Events are built by ``domain/saved_match_events``, the module the match worker uses.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from domain import saved_match_events as events
from domain.saved_match_events import SavedMatchBackfillCompleted, SavedMatchHit

__all__ = [
    "ACTIVE_STATES",
    "PAGE_SIZE",
    "TERMINAL_STATES",
    "BackfillJob",
    "BackfillPage",
    "BackfillState",
    "BackfillStore",
    "ContentScan",
    "SavedMatchBackfillCompleted",
    "SavedMatchHit",
    "completed_event",
    "hit_events",
    "new_backfill_id",
]

#: Documents read, and events published, per page. PutEvents takes 100 entries a call.
PAGE_SIZE = 500


class BackfillState:
    RUNNING = "running"
    COMPLETING = "completing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_STATES = frozenset({BackfillState.RUNNING, BackfillState.COMPLETING})
TERMINAL_STATES = frozenset(
    {BackfillState.COMPLETED, BackfillState.FAILED, BackfillState.CANCELLED}
)


def new_backfill_id() -> str:
    """A fresh backfill id: ``bf_`` and 32 hex digits."""
    return f"bf_{uuid.uuid4().hex}"


@dataclass(frozen=True)
class BackfillJob:
    """The job row of one saved match.

    Attributes:
        tenant_id: The tenant.
        owner_ref: ``collection:{collectionId}:rule:{ruleId}``.
        saved_match_id: The saved match's id.
        target: ``asset`` or ``entity``.
        saved_match_version: The saved match version the job runs for.
        backfill_id: This job's id. A newer job for the same owner has another.
        state: A :class:`BackfillState`.
        after: The last ``doc_id`` emitted, or ``None`` before the first page.
        pit_id: The point-in-time view the scan runs under, kept so a resume continues in it.
        hit_count: Hits emitted up to ``after``.
        seq: Checkpoint counter. A write is conditional on the value it read.
        reason: Why the job failed or was cancelled.
    """

    tenant_id: str
    owner_ref: str
    saved_match_id: str
    target: str
    saved_match_version: int
    backfill_id: str
    state: str = BackfillState.RUNNING
    after: str | None = None
    pit_id: str | None = None
    hit_count: int = 0
    seq: int = 0
    reason: str = ""

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES


@dataclass(frozen=True)
class BackfillPage:
    """One page of the scan.

    ``documents`` are ``(doc_id, doc_seq)`` in ``doc_id`` order. ``after`` is the last
    ``doc_id`` read (``None`` for an empty page) and ``pit_id`` the view to continue in, which
    may differ from the one passed in when the view had to be reopened. ``last`` is true when
    the scan is exhausted.
    """

    documents: Sequence[tuple[str, int]]
    after: str | None
    pit_id: str | None
    last: bool


class ContentScan(Protocol):
    """Reads the tenant's content index. The OpenSearch adapter is ``infra/backfill_scan.py``."""

    def page(
        self,
        tenant_id: str,
        target: str,
        query: dict[str, Any],
        *,
        after: str | None,
        pit_id: str | None,
        size: int,
    ) -> BackfillPage: ...

    def close(self, pit_id: str | None) -> None: ...


class BackfillStore(Protocol):
    """The job row. The DynamoDB adapter is ``infra/saved_match_backfill_store.py``."""

    def get(self, tenant_id: str, owner_ref: str) -> BackfillJob | None: ...

    def checkpoint(
        self, job: BackfillJob, *, after: str | None, pit_id: str | None, hits: int
    ) -> BackfillJob | None:
        """Move the checkpoint of a ``running`` job, adding ``hits``.

        Returns the updated job, or ``None`` when the row is no longer this job in this state
        at this ``seq`` (superseded, cancelled, or moved by another worker).
        """
        ...

    def transition(
        self, job: BackfillJob, to_state: str, *, reason: str = ""
    ) -> BackfillJob | None:
        """Move ``job`` to ``to_state``, only if the row is still this job in its state."""
        ...


def hit_events(job: BackfillJob, documents: Iterable[tuple[str, int]]) -> list[SavedMatchHit]:
    """One hit per matching document of a page, built by the match worker's builder."""
    return events.hits_for_page(
        tenant_id=job.tenant_id,
        saved_match_id=job.saved_match_id,
        owner_ref=job.owner_ref,
        version=job.saved_match_version,
        document_kind=job.target,
        backfill_id=job.backfill_id,
        documents=documents,
    )


def completed_event(job: BackfillJob) -> SavedMatchBackfillCompleted:
    """The completion of ``job``, carrying the hit count its checkpoint recorded."""
    return events.completed(
        tenant_id=job.tenant_id,
        saved_match_id=job.saved_match_id,
        owner_ref=job.owner_ref,
        backfill_id=job.backfill_id,
        version=job.saved_match_version,
        hit_count=job.hit_count,
    )
