"""Rewrite the stored ``path`` of a moved collection's descendants.

A move changes one row: the moved collection's ``parent_id``, ``path`` and ``path_version``.
Every descendant still holds a ``path`` that runs through the old position. This module walks
the descendants and fixes each stored path. It writes **only** core rows and emits nothing: the
relay turns each changed row into ``CollectionAccessChanged``, and the indexer rewrites the
item documents of every row whose ``path`` changed.

**What it trusts.** The moved collection is read from the table (consistent read), never taken
from the event, so the new prefix is the one the table holds now: ``moved.path + [moved.id]``.
The collections index only supplies *candidate* ids (every document whose ``path`` holds the
moved id), paged with ``search_after`` on ``collectionId``; the table row of each candidate is
read and decides.

**Per descendant.** From the row just read, ``new_path = prefix + path[index of moved id + 1:]``.

* the moved id is no longer in the path: the descendant was moved elsewhere (or the index is
  stale). Skip it.
* ``new_path`` equals the path: a replay, or a later move already got there. Skip it.
* otherwise write ``new_path`` conditionally on the row still holding the ``path`` and
  ``path_version`` that were read, and on the moved collection's ``version`` being the one the
  prefix came from (:meth:`CollectionRepository.rewrite_path`, one transaction). If a condition
  fails, read the row again and decide again, a bounded number of times; if the moved collection
  itself changed, start the pass over from its new position.

Every decision is a pure function of the rows as they are now, so a retry, a duplicate message,
messages in any order and two workers on the same subtree all converge on the current paths. A
worker holding the position from before a second move cannot write it after the second move
(the guard on the moved row), and a second move during a pass is also caught by reading the moved
row again at the end: when it changed, the pass runs again (bounded) and the second move's own
message finishes whatever is left.

``path_version`` orders nothing here. Versions of different nodes are independent counters (a
descendant moved ten times holds a higher one than its ancestor moved once), so "rewrite only
when the descendant's version is lower than the move's" would skip a legitimate rewrite. The
guard and the compare-and-set on the row give the ordering instead; ``path_version`` is kept
monotonic and carried for consumers.

**Depth.** The depth check at move time reads a lagging index, so a descendant created in the
window can make the subtree deeper than it looked. Before it writes, the worker checks that
``new_path`` stays under the safety depth (``MAX_PATH_DEPTH``, the bound a create enforces). A
descendant whose new path would reach it is **not rewritten**: it keeps its old path and gets
``path_rewrite_blocked = true`` (:meth:`CollectionRepository.mark_path_rewrite_blocked`), which
makes access to it, and to everything below it, fail closed (not found, except for a tenant
admin) until a later rewrite moves it and clears the flag. The worker logs it, counts it in
``DepthLimitExceeded`` (alarmed) and does NOT fail the message: a blocked branch is a final
state, not something a retry can fix. The branch below a blocked row would be deeper still, so
each of its rows is blocked the same way.

**Bounded.** One OpenSearch page and one batch read at a time, at most
``MAX_CONCURRENCY`` conditional writes in flight, no table scan. A pass that would outlive the
Lambda's budget stops and reports the message failed; the rows done stay done and the retry
skips them.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain.errors import CollectionNotFoundError
from domain.models import MAX_PATH_DEPTH, Collection
from infra.repositories import CollectionRepository

logger = Logger(child=True)

#: Candidates read from the index per page (one batch read of the table per page).
PAGE_SIZE = 500
#: Conditional writes in flight at once.
MAX_CONCURRENCY = 8
#: Reads-and-writes of one descendant before it is reported failed (it keeps changing under us).
MAX_ATTEMPTS_PER_ROW = 4
#: Passes over the subtree when the moved collection moves again during a pass.
MAX_PASSES = 3
#: ``updated_by`` of the rows this worker writes.
ACTOR = "system:path-rewrite"


class DeadlineExceeded(RuntimeError):
    """The pass ran out of time. Rows already rewritten stay rewritten; the message retries."""


class DescendantIndex(Protocol):
    def pages(self, tenant_id: str, collection_id: str) -> Iterator[list[str]]:
        """Candidate ids (the collection's descendants as the index knows them), page by page."""
        ...


class OpenSearchDescendants:
    """Candidates from the collections index: every document whose ``path`` holds the id."""

    def __init__(self, client: Any, index: str, page_size: int = PAGE_SIZE) -> None:
        self._client = client
        self._index = index
        self._page_size = page_size

    def pages(self, tenant_id: str, collection_id: str) -> Iterator[list[str]]:
        after: list[Any] | None = None
        while True:
            body: dict[str, Any] = {
                "size": self._page_size,
                "_source": ["collectionId"],
                "track_total_hits": False,
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {"term": {"path": collection_id}},
                        ]
                    }
                },
                "sort": [{"collectionId": {"order": "asc"}}],
            }
            if after:
                body["search_after"] = after
            response = self._client.search(index=self._index, routing=tenant_id, body=body)
            hits = (response.get("hits") or {}).get("hits") or []
            ids = [h["_source"]["collectionId"] for h in hits if h.get("_source")]
            if ids:
                yield ids
            if len(hits) < self._page_size or not hits[-1].get("sort"):
                return
            after = list(hits[-1]["sort"])


@dataclass
class RewriteResult:
    """What one message's work did."""

    rewritten: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)
    pages: int = 0
    passes: int = 0
    #: Descendants left on their old path and flagged because the new path passes the safety depth.
    blocked: list[str] = field(default_factory=list)
    #: The moved collection is gone (purged): nothing to rewrite.
    moved_missing: bool = False
    #: The moved collection moved again during every pass allowed.
    unsettled: bool = False

    @property
    def complete(self) -> bool:
        return not self.failed and not self.unsettled


def new_path(row: Collection, moved: Collection) -> list[str] | None:
    """The path ``row`` must hold under ``moved``'s current position, or ``None`` when ``row``
    is not under ``moved`` any more."""
    if moved.collection_id not in row.path:
        return None
    index = row.path.index(moved.collection_id)
    return [*moved.path, moved.collection_id, *row.path[index + 1 :]]


def rewrite_descendants(
    repo: CollectionRepository,
    descendants: DescendantIndex,
    collection_id: str,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    concurrency: int = MAX_CONCURRENCY,
) -> RewriteResult:
    """Bring every descendant of ``collection_id`` to the collection's current position.

    ``deadline`` is a ``clock()`` value after which the pass raises :class:`DeadlineExceeded`.
    """
    result = RewriteResult()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for _ in range(MAX_PASSES):
            moved = repo.get(collection_id, consistent=True)
            if moved is None:
                result.moved_missing = True
                return result
            result.passes += 1
            result.failed = []
            stale = False
            for ids in descendants.pages(repo.tenant_id, collection_id):
                if deadline is not None and clock() > deadline:
                    raise DeadlineExceeded()
                result.pages += 1
                rows = repo.get_many([i for i in ids if i != collection_id])
                outcomes = list(pool.map(partial(_rewrite_one, repo, moved), rows.values()))
                for row, outcome in zip(rows.values(), outcomes, strict=True):
                    if outcome == "rewritten":
                        result.rewritten += 1
                    elif outcome == "failed":
                        result.failed.append(row.collection_id)
                    elif outcome == "blocked":
                        result.blocked.append(row.collection_id)
                    elif outcome == "stale":
                        stale = True
                    else:
                        result.skipped += 1
                if stale:
                    break  # the moved collection moved again: start over from its new position
            if stale:
                continue
            again = repo.get(collection_id, consistent=True)
            if again is None:
                result.moved_missing = True
                return result
            if (again.path, again.path_version) == (moved.path, moved.path_version):
                return result
        result.unsettled = True
    return result


def _rewrite_one(repo: CollectionRepository, moved: Collection, row: Collection) -> str:
    """``"rewritten"``, ``"blocked"`` (too deep; flagged, not rewritten), ``"skipped"``,
    ``"stale"`` (the moved collection changed under us) or ``"failed"`` for one descendant."""
    try:
        for _ in range(MAX_ATTEMPTS_PER_ROW):
            path = new_path(row, moved)
            if path is None or path == row.path:
                return "skipped"
            if len(path) >= MAX_PATH_DEPTH:
                if row.path_rewrite_blocked is True:
                    return "blocked"  # already flagged by an earlier pass: nothing to write
                if repo.mark_path_rewrite_blocked(
                    row.collection_id, expected=row, updated_by=ACTOR
                ):
                    logger.error(
                        "Descendant would pass the depth limit; left on its old path",
                        extra={
                            "tenant_id": repo.tenant_id,
                            "collection_id": row.collection_id,
                            "moved_id": moved.collection_id,
                            "new_depth": len(path),
                            "limit": MAX_PATH_DEPTH,
                        },
                    )
                    return "blocked"
                current = repo.get(row.collection_id, consistent=True)
                if current is None:
                    return "skipped"
                row = current
                continue
            if repo.rewrite_path(
                row.collection_id,
                expected=row,
                path=path,
                path_version=moved.path_version,
                updated_by=ACTOR,
                guard=moved,
            ):
                return "rewritten"
            current = repo.get(row.collection_id, consistent=True)
            if current is None:
                return "skipped"
            ancestor = repo.get(moved.collection_id, consistent=True)
            if ancestor is None or ancestor.version != moved.version:
                return "stale"
            row = current
    except CollectionNotFoundError:
        return "skipped"  # purged while we worked
    except Exception:  # noqa: BLE001 - one descendant failing must not stop the others
        logger.exception("Descendant rewrite failed", extra={"collection_id": row.collection_id})
        return "failed"
    logger.warning("Descendant kept changing", extra={"collection_id": row.collection_id})
    return "failed"


def seconds_since(timestamp: str | None, now: float) -> float | None:
    """Seconds between an ISO-8601 event ``timestamp`` and ``now`` (epoch seconds)."""
    if not timestamp:
        return None
    from datetime import UTC, datetime

    try:
        moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, now - moment.timestamp())
