"""Favorites — pure Python, no AWS imports.

A favorite is one row per user and collection (``FAVORITE#COLLECTION#{id}`` under the user's
partition). There is no cap. Favoriting needs read access to a live collection; removing a
favorite needs nothing, so a user can always clean up after a collection became unreadable.
A favorites list shows only collections the caller can read now, decided on rows from the table.
"""

from __future__ import annotations

from domain.access import Caller, can_read
from domain.errors import CollectionNotFoundError, CollectionStateError
from domain.ports import Counts, FavoriteStore
from domain.services import CollectionService, ListPage, Resolved

from shared_utilities.exceptions import ForbiddenError

#: Follow-up pages one request reads when access filtering empties a page.
MAX_PAGES = 4


class FavoritesService:
    def __init__(
        self, collections: CollectionService, store: FavoriteStore, *, tenant_id: str
    ) -> None:
        self._collections = collections
        self._store = store
        self._tenant_id = tenant_id

    def _check_caller(self, caller: Caller) -> None:
        if not caller.user_id or caller.tenant_id != self._tenant_id:
            raise ForbiddenError("Caller does not belong to this tenant")

    def add(self, caller: Caller, collection_id: str) -> Resolved:
        """Favorite a collection. Repeating it changes nothing."""
        resolved = self._collections.load(caller, collection_id)
        if not can_read(resolved.access):
            raise CollectionNotFoundError()
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        self._store.add(caller.user_id, collection_id)
        return resolved

    def remove(self, caller: Caller, collection_id: str) -> None:
        """Remove a favorite. Not an error when it was not one."""
        self._check_caller(caller)
        self._store.remove(caller.user_id, collection_id)

    def counts_for(self, items: list[Resolved]) -> dict[str, Counts]:
        return self._collections.counts_for(items)

    def list(self, caller: Caller, *, limit: int = 50, cursor: str | None = None) -> ListPage:
        """The caller's favorites that they can still read, by collection id."""
        self._check_caller(caller)
        limit = max(1, min(limit, 100))
        items: list[Resolved] = []
        token = cursor or None
        for _ in range(MAX_PAGES):
            page = self._store.list(caller.user_id, limit=limit - len(items), token=token)
            ids = [f.collection_id for f in page.items]
            readable = self._collections.resolve_many(caller, ids) if ids else {}
            items.extend(readable[i] for i in ids if i in readable)
            token = page.next_token
            if len(items) >= limit or token is None:
                break
        return ListPage(items, token)
