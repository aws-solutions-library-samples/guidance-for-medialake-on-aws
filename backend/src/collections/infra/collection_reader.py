"""Reads a collection's core row and its ancestors' for access decisions.

Implements :class:`domain.item_access.CollectionReader` over the collection repository. The
hierarchy service (T3.4) may supply its own; this one needs nothing but the table.
"""

from __future__ import annotations

from collections.abc import Callable

from domain.models import Collection
from infra.repositories import CollectionRepository


class RepositoryCollectionReader:
    """Core rows from the table, one consistent batch read per call."""

    def __init__(
        self,
        repository: CollectionRepository,
        *,
        tenant_wide_allowed: Callable[[], bool] = lambda: False,
    ) -> None:
        self._repository = repository
        self._tenant_wide_allowed = tenant_wide_allowed

    def path_rows(self, collection_ids: list[str]) -> dict[str, list[Collection]]:
        cores = self._repository.get_many(collection_ids)
        wanted = {a for c in cores.values() for a in c.path}.difference(cores)
        known = {**cores, **self._repository.get_many(sorted(wanted))} if wanted else dict(cores)
        paths: dict[str, list[Collection]] = {}
        for collection_id in collection_ids:
            core = cores.get(collection_id)
            if core is None:
                continue
            rows = [core]
            for ancestor_id in reversed(core.path):
                ancestor = known.get(ancestor_id)
                if ancestor is None:
                    break  # a hole in the path: the access function fails closed
                rows.append(ancestor)
            paths[collection_id] = rows
        return paths

    def tenant_wide_allowed(self) -> bool:
        return self._tenant_wide_allowed()
