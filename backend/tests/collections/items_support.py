"""Fixtures shared by the item service, route and lookup tests."""

from __future__ import annotations

from typing import Any

from domain.item_access import Caller, ItemAccess
from domain.items_service import IndexPage, ItemsService
from domain.models import (
    Collection,
    Grant,
    GranteeKind,
    GrantLevel,
    Item,
    Owner,
    OwnerKind,
)
from infra.collection_reader import RepositoryCollectionReader
from infra.item_repository import ItemRepository
from infra.repositories import CollectionRepository

from .support import TABLE_NAME, TENANT

OWNER = "u-owner"
CONTRIBUTOR = "u-contributor"
VIEWER = "u-viewer"
STRANGER = "u-stranger"
ADMIN = "u-admin"


def caller(user_id: str, *, admin: bool = False, tenant: str = TENANT) -> Caller:
    return Caller(user_id=user_id, tenant_id=tenant, is_tenant_admin=admin)


def asset(asset_id: str = "a1") -> dict[str, Any]:
    return {"kind": "asset", "assetId": asset_id}


def entity(entity_id: str = "e1") -> dict[str, Any]:
    return {"kind": "entity", "entityId": entity_id}


def pages(asset_id: str = "a1", start: int = 1, end: int = 3) -> dict[str, Any]:
    return {
        "kind": "asset_segment",
        "assetId": asset_id,
        "extent": {"kind": "page_range", "pageStart": start, "pageEnd": end},
    }


def asset_key(asset_id: str = "a1") -> str:
    return f"ASSET#{asset_id}"


def segment_key(asset_id: str = "a1", start: int = 1, end: int = 3) -> str:
    return f"ASEG#{asset_id}#G#{start:06d}#{end:06d}"


def make_collection(collection_id: str, *, parent: Collection | None = None, **extra: Any):
    owner = extra.pop("owner", Owner(kind=OwnerKind.USER, id=OWNER))
    path = extra.pop("path", None)
    parent_id = extra.pop("parent_id", None)
    return Collection(
        tenant_id=TENANT,
        collection_id=collection_id,
        name=extra.pop("name", f"Collection {collection_id}"),
        owner=owner,
        parent_id=parent.collection_id if parent else parent_id,
        path=path
        if path is not None
        else [*(parent.path if parent else []), *([parent.collection_id] if parent else [])],
        created_by=OWNER,
        updated_by=OWNER,
        **extra,
    )


def grant(user_id: str, level: GrantLevel) -> Grant:
    return Grant(grantee_kind=GranteeKind.USER, grantee_id=user_id, level=level, granted_by=OWNER)


class TableSearcher:
    """The items index as the table says it, with no lag: items by ``orderKey`` then ``refKey``."""

    def __init__(self, items: ItemRepository) -> None:
        self._items = items
        self.calls: list[dict[str, Any]] = []

    def _all(self, collection_id: str) -> list[Item]:
        rows: list[Item] = []
        token = None
        while True:
            page = self._items.list(collection_id, limit=500, token=token)
            rows.extend(page.items)
            token = page.next_token
            if token is None:
                return sorted(rows, key=lambda i: (i.order_key, i.ref_key))

    def last_order_key(self, tenant_id: str, collection_id: str) -> str | None:
        rows = self._all(collection_id)
        return rows[-1].order_key if rows else None

    def page(self, tenant_id, collection_id, *, excluded, limit, search_after):
        self.calls.append(
            {"tenant": tenant_id, "after": search_after, "excluded": excluded, "limit": limit}
        )
        rows = [r for r in self._all(collection_id) if r.excluded == excluded]
        if search_after:
            rows = [r for r in rows if [r.order_key, r.ref_key] > list(search_after)]
        shown = rows[:limit]
        docs = [
            {
                "tenantId": tenant_id,
                "collectionId": collection_id,
                "kind": r.kind.value,
                "refKey": r.ref_key,
                "refId": r.ref_key.split("#")[1],
                "orderKey": r.order_key,
                "inclusions": {k: v.model_dump(mode="json") for k, v in r.inclusions.items()},
                "excluded": r.excluded,
                "itemVersion": r.item_version,
            }
            for r in shown
        ]
        more = len(rows) > limit
        return IndexPage(docs, [shown[-1].order_key, shown[-1].ref_key] if more else None)


class World:
    """A table, the item service over it and helpers to build collections and callers."""

    def __init__(self, dynamodb, clock, *, type_rules=None, store=None, references=None) -> None:
        self.collections = CollectionRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.items = ItemRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.searcher = TableSearcher(self.items)
        self.reader = RepositoryCollectionReader(self.collections)
        self.service = ItemsService(
            store or self.items,
            ItemAccess(self.reader),
            self.searcher,
            type_rules=type_rules,
            references=references,
        )

    def create(self, collection_id: str, *, grants: dict[str, GrantLevel] | None = None, **extra):
        stored = self.collections.create(make_collection(collection_id, **extra))
        for user_id, level in (grants or {}).items():
            self.collections.set_grant(collection_id, grant(user_id, level), updated_by=OWNER)
        return stored
