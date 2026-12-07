"""The reconcile loop's catalog read, over Schema's block mappings (design 7.3).

``shared_utilities.tenant_index.reconcile`` reads a :class:`CatalogRead` whose items
answer ``derivation()``, ``introduced_at()`` and ``flagged_paths()``. Schema derives each
published major's mapping at publish and serves the merged mapping per namespace from
``GET /v1/schemas/mappings``; this module turns those items into the loop's shape.

A read that fails arrives as ``CatalogRead(error=...)`` so the run records
``pending-schemas``. An outage is never read as an empty catalog, which would leave every
new path unmapped with nothing to say so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from shared_utilities.content_indexes import DocumentKind
from shared_utilities.content_mapping import (
    FAMILY_BY_KIND,
    Derivation,
    Family,
    derivation_from_mapping,
)
from shared_utilities.schema_client import SchemaClient, SchemaUnavailableError
from shared_utilities.tenant_index import CatalogRead

__all__ = [
    "SOURCE_SERVICE",
    "BlockMappingItem",
    "catalog_reader",
    "kinds_for",
]

#: The identity the catalog read is signed with. ``index-service`` holds ``schemas:read``.
SOURCE_SERVICE = "index-service"


def kinds_for(family: Family | str) -> dict[str, DocumentKind]:
    """``{kind: document kind}`` of the block kinds mapped into ``family``."""
    family = Family(family)
    return {kind: DocumentKind(kind) for kind, owner in FAMILY_BY_KIND.items() if owner is family}


@dataclass(frozen=True)
class BlockMappingItem:
    """One namespace of ``GET /schemas/mappings``, in the reconcile loop's item shape."""

    namespace: str
    kind: str
    revision: int
    mapping: Mapping[str, Any]
    introduced: Mapping[str, str] = field(default_factory=dict)
    flagged: Mapping[str, Any] = field(default_factory=dict)
    #: There is no tenant extension of a block on this branch, so it never moves.
    ext_version: int = 0

    @classmethod
    def from_wire(cls, item: Mapping[str, Any]) -> BlockMappingItem:
        return cls(
            namespace=str(item["namespace"]),
            kind=str(item["kind"]),
            revision=int(item.get("revision") or 0),
            mapping=MappingProxyType(dict(item.get("mapping") or {})),
            introduced=MappingProxyType(dict(item.get("introducedAt") or {})),
            flagged=MappingProxyType(dict(item.get("flaggedPaths") or {})),
        )

    def derivation(self) -> Derivation:
        return derivation_from_mapping(self.namespace, self.kind, self.mapping)

    def introduced_at(self) -> dict[str, str]:
        """``{relative path: first publish}``; a nested path inherits its field's stamp."""
        return {
            path: self.introduced[path.split(".", 1)[0]]
            for path in self.derivation().paths
            if path.split(".", 1)[0] in self.introduced
        }

    def flagged_paths(self) -> dict[str, Any]:
        return dict(self.flagged)


def catalog_reader(
    tenant: str, family: Family | str, *, client: SchemaClient
) -> Callable[[bool], CatalogRead]:
    """A ``read_catalog(full)`` for one tenant and family (design 7.4 steps 3 and 8).

    ``full`` is ignored: the mappings route has one shape, and the re-check needs the
    revisions it carries anyway.
    """
    kinds = tuple(kinds_for(family))

    def read(full: bool) -> CatalogRead:
        del full
        try:
            items = client.list_mappings(tenant, kinds=kinds)
        except SchemaUnavailableError as exc:
            return CatalogRead(error=str(exc))
        try:
            return CatalogRead(items=tuple(BlockMappingItem.from_wire(item) for item in items))
        except (KeyError, TypeError, ValueError) as exc:
            return CatalogRead(error=f"unreadable mapping item: {exc}")

    return read
