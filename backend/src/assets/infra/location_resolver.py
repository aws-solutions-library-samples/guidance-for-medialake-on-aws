"""Resolve request Locations (``{rootId, key}``) against the tenant's storage roots.

Every route that accepts a Location calls :meth:`LocationResolver.bind` before it reads
or writes anything: a reference to a root the tenant does not have, or a key outside the
root, is refused (:class:`domain.storage_roots.LocationRefused`, mapped to a 422 by the
API handler) before any pointer or row is touched.
"""

from __future__ import annotations

from collections.abc import Iterable

from domain.representation_request import StorageRefIn
from domain.storage_roots import StorageRoot, resolve_location
from infra.root_directory import RootDirectory


class LocationResolver:
    def __init__(self, roots: RootDirectory) -> None:
        self._roots = roots

    def root(self, tenant_id: str, root_id: str) -> StorageRoot | None:
        return self._roots.get(tenant_id, root_id)

    def bind(self, tenant_id: str, ref: StorageRefIn, *, root: StorageRoot | None = None) -> None:
        """Resolve one Location in place. ``root`` skips the read when the caller has it."""
        if root is None or root.root_id != ref.root_id:
            root = self._roots.get(tenant_id, ref.root_id)
        ref.bind(
            resolve_location(
                root, root_id=ref.root_id, key=ref.key, object_version_id=ref.object_version_id
            )
        )

    def bind_all(self, tenant_id: str, refs: Iterable[StorageRefIn]) -> None:
        """Resolve several Locations, reading each root once."""
        cache: dict[str, StorageRoot | None] = {}
        for ref in refs:
            if ref.root_id not in cache:
                cache[ref.root_id] = self._roots.get(tenant_id, ref.root_id)
            ref.bind(
                resolve_location(
                    cache[ref.root_id],
                    root_id=ref.root_id,
                    key=ref.key,
                    object_version_id=ref.object_version_id,
                )
            )
