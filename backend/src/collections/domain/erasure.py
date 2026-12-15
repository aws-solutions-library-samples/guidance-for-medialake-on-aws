"""Tenant erasure — pure Python over ports.

Collections has no tenant partition to drop: a tenant's rows sit under one partition per
collection, one per user (favorites) and one per type, and its index documents under two
OpenSearch indexes. The sweeper therefore walks the data it can name:

``collections``  the hierarchy from the root, through the ``by-parent`` index, children first.
                 For each collection it deletes the item and rule rows, the by-grantee rows its
                 grants name and deletes the core row
                 last. The core row is the only way back to a collection, so a crash at any
                 point leaves a collection the next pass finds and finishes.
``types``        the type rows (the ``by-parent`` type partition).
``favorites``    every favorite of the tenant (the ``by-parent`` favorites partition).
``index``        collections the collections index still lists that the walk did not reach
                 (rows whose parent is gone), then every document of the tenant in both indexes.
``display``      every object under the tenant's folder in the Display bucket (``tenant/<id>/``),
                 at once: the covers uploaded to collections are deleted, not tagged for a
                 lifecycle rule, because a wipe that left them for 30 days would not be a wipe.
``ack``          ``TenantDataErased``.

The data itself is the progress: a deleted row is no longer listed, so a pass that resumes after
a crash does only what is left. The checkpoint row records the phase reached (it only moves
forward) and the running counts, so a resume skips finished phases and the ack carries totals.
A phase is re-run from its start when the checkpoint was lost, which is harmless.

The index lags the table, so a row deleted a moment ago can still be listed. Each phase
remembers what it has deleted in this pass and treats a listing that holds nothing new as empty.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from aws_lambda_powertools import Logger
from domain.models import Collection, Page

logger = Logger(child=True)

#: The domain name acknowledged to Audit.
DOMAIN = "collections"
#: ``erasure_contract_version`` published when the request names none.
DEFAULT_CONTRACT_VERSION = "1"

PHASES = ("collections", "types", "favorites", "index", "display", "ack")
PAGE_SIZE = 100
#: Checkpoint every this many collections, so a long walk does not write per collection.
CHECKPOINT_EVERY = 25


class OutOfTimeError(RuntimeError):
    """The time budget is spent. The request retries and resumes from the checkpoint."""


@dataclass
class Checkpoint:
    phase: str = PHASES[0]
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def phase_no(self) -> int:
        return PHASES.index(self.phase)


class ErasureStore(Protocol):
    """The table side of the sweep. Every list is a key query; nothing scans."""

    def load_checkpoint(self) -> Checkpoint | None: ...

    def save_checkpoint(self, checkpoint: Checkpoint) -> None:
        """Write the checkpoint unless a later phase is already stored (it never goes back)."""
        ...

    def delete_checkpoint(self) -> None: ...

    def child_ids(self, parent_id: str | None, *, token: str | None, limit: int) -> Page[str]:
        """Collections under ``parent_id`` (``None`` = the root level), deleted ones included."""
        ...

    def get_collection(self, collection_id: str) -> Collection | None: ...

    def delete_collection_rows(self, collection_id: str) -> int:
        """Delete the collection's item and rule rows (not the core row). Returns the items."""
        ...

    def delete_grantee_rows(self, collection: Collection) -> int: ...

    def delete_collection_row(self, collection_id: str) -> None: ...

    def type_keys(self, *, token: str | None, limit: int) -> Page[dict[str, str]]: ...

    def favorite_keys(self, *, token: str | None, limit: int) -> Page[dict[str, str]]: ...

    def delete_keys(self, keys: list[dict[str, str]]) -> None: ...


class TenantIndexes(Protocol):
    """The tenant's documents in the collections and items indexes."""

    def stragglers(self, *, after: str | None, limit: int) -> list[str]:
        """Collection ids in the collections index, ascending, after ``after``."""
        ...

    def delete_documents(self) -> int:
        """Delete every document of the tenant from both indexes. Returns how many went."""
        ...


class TenantDisplayArt(Protocol):
    def erase_tenant(self) -> int:
        """Delete every object (every version) under the tenant's Display folder. Returns how
        many went. Raises when any object could not be deleted, so the request retries."""
        ...


class ErasureAck(Protocol):
    def publish(self, counts: dict[str, int], *, contract_version: str) -> bool:
        """Publish ``TenantDataErased``; ``False`` when the bus did not accept it."""
        ...


@dataclass(frozen=True)
class ErasureReport:
    counts: dict[str, int]
    resumed_from: str


class TenantErasure:
    """Erase one tenant's Collections data and acknowledge it."""

    def __init__(
        self,
        *,
        store: ErasureStore,
        indexes: TenantIndexes,
        display_art: TenantDisplayArt,
        ack: ErasureAck,
        should_stop: Callable[[], bool] = lambda: False,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self._store = store
        self._indexes = indexes
        self._display_art = display_art
        self._ack = ack
        self._should_stop = should_stop
        self._page_size = page_size
        self._counts: dict[str, int] = {}
        self._erased: set[str] = set()

    def _count(self, name: str, n: int = 1) -> None:
        self._counts[name] = self._counts.get(name, 0) + n

    def _check_time(self) -> None:
        if self._should_stop():
            raise OutOfTimeError("erasure time budget spent")

    # --- the run ---

    def run(self, *, contract_version: str = DEFAULT_CONTRACT_VERSION) -> ErasureReport:
        """Finish the erasure. Raises ``OutOfTimeError`` (retry) or the first hard failure."""
        checkpoint = self._store.load_checkpoint() or Checkpoint()
        resumed_from = checkpoint.phase
        self._counts = dict(checkpoint.counts)
        steps: dict[str, Callable[[], None]] = {
            "collections": self._erase_collections,
            "types": self._erase_types,
            "favorites": self._erase_favorites,
            "index": self._erase_indexes,
            "display": self._erase_display_art,
        }
        for phase in PHASES[:-1]:
            if PHASES.index(phase) < checkpoint.phase_no:
                continue
            steps[phase]()
            checkpoint = Checkpoint(PHASES[PHASES.index(phase) + 1], dict(self._counts))
            self._store.save_checkpoint(checkpoint)
        if not self._ack.publish(dict(self._counts), contract_version=contract_version):
            raise RuntimeError("TenantDataErased was not accepted by the bus")
        self._store.delete_checkpoint()
        return ErasureReport(dict(self._counts), resumed_from)

    # --- collections ---

    def _next_child(self, parent: str | None) -> str | None:
        """A child of ``parent`` not yet erased in this pass, or ``None``."""
        token = None
        while True:
            page = self._store.child_ids(parent, token=token, limit=self._page_size)
            for child in page.items:
                if child not in self._erased:
                    return child
            token = page.next_token
            if token is None:
                return None

    def _erase_collections(self) -> None:
        stack: list[str | None] = [None]
        since_checkpoint = 0
        while stack:
            self._check_time()
            parent = stack[-1]
            child = self._next_child(parent)
            if child is not None:
                stack.append(child)
                continue
            stack.pop()
            if parent is None:
                continue
            self.erase_collection(parent)
            since_checkpoint += 1
            if since_checkpoint >= CHECKPOINT_EVERY:
                since_checkpoint = 0
                self._store.save_checkpoint(Checkpoint(PHASES[0], dict(self._counts)))

    def erase_collection(self, collection_id: str) -> None:
        """Every row of one collection, its core row last. Safe to repeat."""
        collection = self._store.get_collection(collection_id)
        items = self._store.delete_collection_rows(collection_id)
        self._count("items", items)
        if collection is not None:
            self._count("grant_rows", self._store.delete_grantee_rows(collection))
            self._store.delete_collection_row(collection_id)
            self._count("collections")
        self._erased.add(collection_id)

    # --- types and favorites ---

    def _drain(self, list_page: Callable[..., Page[dict[str, str]]], counter: str) -> None:
        seen: set[tuple[str, str]] = set()
        while True:
            self._check_time()
            fresh: list[dict[str, str]] = []
            token = None
            while True:
                page = list_page(token=token, limit=self._page_size)
                fresh += [k for k in page.items if (k["PK"], k["SK"]) not in seen]
                token = page.next_token
                if token is None or len(fresh) >= self._page_size:
                    break
            if not fresh:
                return
            self._store.delete_keys(fresh)
            seen.update((k["PK"], k["SK"]) for k in fresh)
            self._count(counter, len(fresh))

    def _erase_types(self) -> None:
        self._drain(self._store.type_keys, "types")

    def _erase_favorites(self) -> None:
        self._drain(self._store.favorite_keys, "favorites")

    # --- indexes ---

    def _erase_indexes(self) -> None:
        after = None
        while True:
            self._check_time()
            ids = self._indexes.stragglers(after=after, limit=self._page_size)
            if not ids:
                break
            for collection_id in ids:
                if collection_id not in self._erased:
                    self.erase_collection(collection_id)
                    self._count("stragglers")
            after = ids[-1]
        self._count("index_documents", self._indexes.delete_documents())

    # --- display bucket ---

    def _erase_display_art(self) -> None:
        self._check_time()
        self._count("display_objects", self._display_art.erase_tenant())
