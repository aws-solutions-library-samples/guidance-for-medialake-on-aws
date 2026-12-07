"""The caller's per-tenant content indexes, read from their ``CONTENTINDEX`` rows.

``GET /indexes/search-indexes`` lists the tenant's ``assets_{t}``, ``entities_{t}`` and
``vectors_{t}`` indexes beside its registry records (design 8, indexes row). The rows are
the reconciler's own (``content_index_reconcile/wiring.py``), in this service's table, so
the listing reads the same item the reconciler writes and cannot describe an index the
reconciler does not know.

A content index is created and deleted by the reconciler alone, so its record is
``is_system`` (delete is refused) and its ``status`` is the row ``state`` mapped onto the
registry vocabulary; the raw ``state`` rides along for the page to show.
"""

from __future__ import annotations

from collections.abc import Callable

from domain.models import SearchIndex

from shared_utilities.content_index_store import DynamoContentIndexStore
from shared_utilities.content_indexes import is_tenant_id, parse_name, physical
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import ContentIndexRow, IndexState

__all__ = ["get_content_index", "list_content_indexes", "to_search_index"]

#: Row ``state`` → registry ``status``. A tombstoned index is on its way out; the
#: others say whether the index takes reads yet.
_STATUS: dict[IndexState, str] = {
    IndexState.PROVISIONING: "creating",
    IndexState.PENDING_SCHEMAS: "pending",
    IndexState.ACTIVE: "active",
    IndexState.REFUSED_CAPACITY: "failed",
    IndexState.TOMBSTONED: "deleting",
}

_NAMES: dict[Family, str] = {
    Family.ASSETS: "Assets and segments",
    Family.ENTITIES: "Entities and relationships",
    Family.VECTORS: "Vectors",
}

_DESCRIPTIONS: dict[Family, str] = {
    Family.ASSETS: "The tenant's asset and segment documents, mapped from its asset blocks.",
    Family.ENTITIES: "The tenant's entity and relationship documents, mapped from its entity blocks.",
    Family.VECTORS: "The tenant's content vector index.",
}

StoreFactory = Callable[[Family], DynamoContentIndexStore]


def to_search_index(family: Family, row: ContentIndexRow) -> SearchIndex:
    """The registry-shaped record of one content index row."""
    name = row.physical_index or physical(family, row.tenant)
    stamp = row.last_run_at or ""
    return SearchIndex(
        id=name,
        name=_NAMES[family],
        description=_DESCRIPTIONS[family],
        index_type="vector" if family is Family.VECTORS else "keyword",
        storage_backend="opensearch",
        provisioning_mode="system",
        status=_STATUS[row.state],
        state=row.state.value,
        family=family.value,
        is_system=True,
        is_default=True,
        version=row.revision,
        created_at=stamp,
        created_by="indexes-reconcile",
        updated_at=stamp,
        physical_index_name=name,
    )


def _factory(table_name: str) -> StoreFactory:
    return lambda family: DynamoContentIndexStore(table_name, family)


def list_content_indexes(
    table_name: str, tenant: str, *, stores: StoreFactory | None = None
) -> list[SearchIndex]:
    """The tenant's content indexes, in family order; none for a tenant without rows."""
    if not is_tenant_id(tenant):
        return []
    stores = stores or _factory(table_name)
    out: list[SearchIndex] = []
    for family in Family:
        row = stores(family).get(tenant)
        if row is not None:
            out.append(to_search_index(family, row))
    return out


def get_content_index(
    table_name: str, tenant: str, index_id: str, *, stores: StoreFactory | None = None
) -> SearchIndex | None:
    """The content index ``index_id`` names, when it is one of the caller's own."""
    parsed = parse_name(index_id)
    if parsed is None or parsed.role is not None or parsed.tenant != tenant:
        return None
    row = (stores or _factory(table_name))(parsed.family).get(tenant)
    if row is None:
        return None
    record = to_search_index(parsed.family, row)
    return record if record.id == index_id else None
