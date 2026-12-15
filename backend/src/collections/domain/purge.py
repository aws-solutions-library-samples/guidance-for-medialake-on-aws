"""Purge of a deleted subtree — pure Python, no AWS imports.

The one-shot schedule of a deleted root fires into the purge worker's queue. The worker calls
:meth:`PurgePlan.run` with the tenant and the root id (design: Hierarchy, Purge).

**What the run does.** It re-reads the root and exits when the root is gone, is no longer
deleted, or is not yet past its date. Otherwise it *claims* the root (``purge_started_at``,
a conditional write on ``status = deleted``). A recovery is conditional on the claim being
absent, so exactly one of the two wins: a recovered root is never half purged, and a claimed
root can no longer be recovered. Then it removes the subtree:

1. the descendants the collections index names by ``path`` (a query, no scan), each one fully:
   rule rows (saved matches deregistered from Search first), every other row of the
   collection's partition (items), the favorites that name it, the core row with its grantee
   index rows, and only then the cover uploads;
2. a walk of the by-parent index from the root, which finds what the index did not list (an
   index that lags or lost a document) and costs one query when nothing is left;
3. the root, last, which makes the deletion visible as ``CollectionPurged`` through the relay.

**Resuming.** Every step is idempotent and removes what it finishes, so the table is the
checkpoint: a run that stops (out of time, a crash, a failed call) is repeated from the top
and skips what is gone. The progress row only carries what cannot be recovered from the table,
the cover of a collection whose core row is about to be deleted: it is written before the
delete, and the cover is reclaimed (tagged) after the core row is gone, so a crash in between
loses nothing.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from domain import cover as cv
from domain.models import SOFT_DELETE_RETENTION_DAYS, Collection, CollectionStatus, Page
from domain.ports import CoverReclaimer

#: The schedule is created a moment before the row is marked deleted, so it may fire this much
#: before ``deleted_at`` plus the retention. A run inside the margin is due.
DUE_MARGIN = timedelta(minutes=5)
#: Rows handled per round trip.
BATCH_SIZE = 100


def rule_owner_ref(collection_id: str, rule_id: str) -> str:
    """The Search ``ownerRef`` of a rule: ``collection:{collectionId}:rule:{ruleId}``."""
    return f"collection:{collection_id}:rule:{rule_id}"


class PurgeStore(Protocol):
    """The table operations a purge needs. ``infra/purge_store.py`` implements it."""

    def get(self, collection_id: str) -> Collection | None: ...

    def get_many(self, collection_ids: Sequence[str]) -> dict[str, Collection]: ...

    def claim(self, collection_id: str, *, started_at: str) -> Collection | None:
        """Mark a deleted root as being purged; ``None`` when it is gone or not deleted."""
        ...

    def stamp_purge_root(self, collection_id: str, root_id: str) -> None:
        """Record on a descendant's core row which deleted root it is removed with."""
        ...

    def child_ids(self, parent_id: str, *, limit: int, token: str | None = None) -> Page[str]:
        """Ids of the collections whose parent is ``parent_id`` (by-parent index, deleted too)."""
        ...

    def rule_ids(self, collection_id: str, *, limit: int) -> list[str]: ...

    def delete_rule(self, collection_id: str, rule_id: str) -> None: ...

    def other_row_keys(self, collection_id: str, *, limit: int) -> list[dict[str, str]]:
        """Keys of the rows in the collection's partition other than its core row and the
        purge progress row (items, and anything a later ticket adds)."""
        ...

    def delete_rows(self, keys: list[dict[str, str]]) -> None: ...

    def remove_favorites(self, collection_id: str) -> int: ...

    def hard_delete(self, collection_id: str, *, under_root: str | None = None) -> bool: ...

    def keep_cover(self, root_id: str, collection_id: str, cover: Mapping[str, Any]) -> None: ...

    def kept_covers(self, root_id: str) -> dict[str, dict[str, Any]]: ...

    def drop_cover(self, root_id: str, collection_id: str) -> None: ...

    def clear_progress(self, root_id: str) -> None: ...


class SubtreeIndex(Protocol):
    """Descendants of a collection from the collections index, by ``path``."""

    def descendant_ids(
        self, tenant_id: str, root_id: str, *, after: str | None, size: int
    ) -> list[str]:
        """Up to ``size`` ids of collections with ``root_id`` in their path, ascending, after ``after``."""
        ...


class SavedMatchRegistry(Protocol):
    """Search's saved matches, where a rule is registered."""

    def deregister(self, tenant_id: str, owner_ref: str) -> None:
        """Remove the saved match of ``owner_ref``. Idempotent: an unknown ref is not an error."""
        ...


class PurgeCleanup(Protocol):
    """What happens to the root's schedule once the purge is decided."""

    def cancel(self, tenant_id: str, collection_id: str) -> None: ...


class PurgeOutcome(StrEnum):
    #: The root row is gone: nothing to do (a replay, or a purge finished by an earlier run).
    GONE = "gone"
    #: The root is not deleted any more (recovered): the schedule is a leftover.
    NOT_DELETED = "not_deleted"
    #: The root is deleted but its date has not come.
    NOT_DUE = "not_due"
    #: The subtree and the root are removed.
    PURGED = "purged"
    #: The run ran out of time. Everything it finished is kept; run it again.
    INCOMPLETE = "incomplete"


@dataclass
class PurgeResult:
    outcome: PurgeOutcome
    collections: int = 0
    rules: int = 0
    rows: int = 0
    favorites: int = 0
    covers: int = 0
    #: Collections found by the by-parent walk that the index had not listed.
    unindexed: int = 0


class OutOfTime(Exception):
    """The time budget of the run is spent."""


class PurgePlan:
    """The purge of one tenant's deleted root."""

    def __init__(
        self,
        store: PurgeStore,
        index: SubtreeIndex,
        saved_matches: SavedMatchRegistry,
        covers: CoverReclaimer,
        schedule: PurgeCleanup,
        *,
        now: Callable[[], datetime],
        timestamp: Callable[[], str],
        has_time: Callable[[], bool] = lambda: True,
        retention_days: int = SOFT_DELETE_RETENTION_DAYS,
    ) -> None:
        self._store = store
        self._index = index
        self._saved_matches = saved_matches
        self._covers = covers
        self._schedule = schedule
        self._now = now
        self._timestamp = timestamp
        self._has_time = has_time
        self._retention = timedelta(days=retention_days)

    # --- entry ---

    def run(self, tenant_id: str, root_id: str) -> PurgeResult:
        root = self._store.get(root_id)
        if root is None:
            self._finish(tenant_id, root_id)
            return PurgeResult(PurgeOutcome.GONE)
        if root.status is not CollectionStatus.DELETED:
            self._release_schedule(tenant_id, root_id)
            return PurgeResult(PurgeOutcome.NOT_DELETED)
        if root.purge_started_at is None and not self._due(root):
            return PurgeResult(PurgeOutcome.NOT_DUE)
        if self._store.claim(root_id, started_at=self._timestamp()) is None:
            # Recovered (the claim lost the race), or purged, between the read and the claim.
            return self.run(tenant_id, root_id)

        result = PurgeResult(PurgeOutcome.PURGED)
        try:
            self._reclaim_kept_covers(tenant_id, root_id, result)
            self._purge_indexed(tenant_id, root_id, result)
            self._purge_unindexed(tenant_id, root_id, result)
            self._purge_collection(tenant_id, root_id, root_id, result)
        except OutOfTime:
            result.outcome = PurgeOutcome.INCOMPLETE
            return result
        self._finish(tenant_id, root_id)
        return result

    # --- decisions ---

    def _due(self, root: Collection) -> bool:
        if not root.deleted_at:
            return False
        deleted_at = datetime.fromisoformat(root.deleted_at.replace("Z", "+00:00"))
        return self._now() >= deleted_at + self._retention - DUE_MARGIN

    def _check_time(self) -> None:
        if not self._has_time():
            raise OutOfTime

    def _release_schedule(self, tenant_id: str, root_id: str) -> None:
        # A leftover schedule is harmless (the worker exits on an active root), so a failure
        # here must not turn a decided "nothing to do" into a retry.
        with contextlib.suppress(Exception):
            self._schedule.cancel(tenant_id, root_id)

    def _finish(self, tenant_id: str, root_id: str) -> None:
        """The purge is over: drop the progress row and the schedule bookkeeping."""
        self._store.clear_progress(root_id)
        self._schedule.cancel(tenant_id, root_id)

    # --- discovery ---

    def _purge_indexed(self, tenant_id: str, root_id: str, result: PurgeResult) -> None:
        after: str | None = None
        while True:
            self._check_time()
            ids = self._index.descendant_ids(tenant_id, root_id, after=after, size=BATCH_SIZE)
            if not ids:
                return
            after = ids[-1]
            rows = self._store.get_many(ids)
            for collection_id in ids:
                row = rows.get(collection_id)
                # The index can be stale: only a collection whose own row still lists the root
                # in its path goes. A missing row is an earlier run's work.
                if row is None or root_id not in row.path:
                    continue
                self._purge_collection(tenant_id, root_id, collection_id, result)

    def _purge_unindexed(self, tenant_id: str, root_id: str, result: PurgeResult) -> None:
        """Walk the by-parent index from the root and remove what is still there.

        After the indexed pass this finds nothing, in one query. When the index missed a
        collection, the walk reaches it and its whole subtree.
        """
        found: list[str] = []
        queue = [root_id]
        while queue:
            self._check_time()
            parent = queue.pop(0)
            token: str | None = None
            while True:
                page = self._store.child_ids(parent, limit=BATCH_SIZE, token=token)
                found.extend(page.items)
                queue.extend(page.items)
                token = page.next_token
                if token is None:
                    break
        for collection_id in reversed(found):  # deepest first
            self._purge_collection(tenant_id, root_id, collection_id, result)
            result.unindexed += 1

    # --- one collection ---

    def _purge_collection(
        self, tenant_id: str, root_id: str, collection_id: str, result: PurgeResult
    ) -> None:
        self._check_time()
        row = self._store.get(collection_id)
        if row is None:
            return
        is_root = collection_id == root_id
        if not is_root:
            self._store.stamp_purge_root(collection_id, root_id)
        self._remove_rules(tenant_id, collection_id, result)
        self._remove_rows(collection_id, result)
        result.favorites += self._store.remove_favorites(collection_id)
        self._check_time()
        # The cover is read now and kept in the progress row: once the core row is gone it
        # cannot be read again, and it may only be released after that.
        if row.cover:
            self._store.keep_cover(root_id, collection_id, row.cover)
        removed = self._store.hard_delete(collection_id, under_root=None if is_root else root_id)
        if removed:
            result.collections += 1
        if row.cover:
            self._covers.reclaim(tenant_id, sorted(cv.upload_keys(row.cover)))
            self._store.drop_cover(root_id, collection_id)
            result.covers += 1

    def _remove_rules(self, tenant_id: str, collection_id: str, result: PurgeResult) -> None:
        while True:
            self._check_time()
            rule_ids = self._store.rule_ids(collection_id, limit=BATCH_SIZE)
            if not rule_ids:
                return
            for rule_id in rule_ids:
                # Search first, the row second: a failure between them repeats the
                # deregistration, which is idempotent, and never strands a saved match.
                self._saved_matches.deregister(tenant_id, rule_owner_ref(collection_id, rule_id))
                self._store.delete_rule(collection_id, rule_id)
                result.rules += 1

    def _remove_rows(self, collection_id: str, result: PurgeResult) -> None:
        while True:
            self._check_time()
            keys = self._store.other_row_keys(collection_id, limit=BATCH_SIZE)
            if not keys:
                return
            self._store.delete_rows(keys)
            result.rows += len(keys)

    # --- covers ---

    def _reclaim_kept_covers(self, tenant_id: str, root_id: str, result: PurgeResult) -> None:
        """Release the covers of collections an earlier run deleted before it could tag them."""
        for collection_id, cover in self._store.kept_covers(root_id).items():
            if self._store.get(collection_id) is not None:
                continue  # its core row is still there: this run purges it and tags then
            self._covers.reclaim(tenant_id, sorted(cv.upload_keys(cover)))
            self._store.drop_cover(root_id, collection_id)
            result.covers += 1
