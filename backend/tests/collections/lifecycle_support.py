"""Builders for the lifecycle, orphan and erasure tests."""

from __future__ import annotations

from typing import Any

from domain.lifecycle_service import LifecycleService
from domain.models import GranteeKind, GrantLevel, ItemKind, ItemRef, Owner, OwnerKind
from infra.aux_repositories import FavoriteRepository
from infra.item_repository import ItemRepository
from infra.lifecycle_adapters import ConditionalCoverFallback
from infra.repositories import CollectionRepository

from .items_support import OWNER, grant, make_collection
from .support import TABLE_NAME, TENANT

ADMIN = "u-admin"
USER = "u-leaving"
OTHER = "u-other"
TEAM = "team-1"


def asset_ref(asset_id: str) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}", ref={"kind": "asset", "assetId": asset_id}
    )


def segment_ref(asset_id: str, start: int = 1, end: int = 3) -> ItemRef:
    key = f"ASEG#{asset_id}#G#{start:06d}#{end:06d}"
    return ItemRef(
        kind=ItemKind.ASSET_SEGMENT,
        ref_key=key,
        ref={
            "kind": "asset_segment",
            "assetId": asset_id,
            "extent": {"kind": "page_range", "pageStart": start, "pageEnd": end},
        },
    )


def entity_ref(entity_id: str) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ENTITY,
        ref_key=f"ENTITY#{entity_id}",
        ref={"kind": "entity", "entityId": entity_id},
    )


class Tables:
    """The repositories over one moto table for one tenant."""

    def __init__(self, dynamodb, clock, tenant: str = TENANT) -> None:
        self.tenant = tenant
        self.collections = CollectionRepository(TABLE_NAME, tenant, dynamodb=dynamodb, clock=clock)
        self.items = ItemRepository(TABLE_NAME, tenant, dynamodb=dynamodb, clock=clock)
        self.favorites = FavoriteRepository(TABLE_NAME, tenant, dynamodb=dynamodb, clock=clock)
        self.counter = 0

    def collection(self, collection_id: str, **extra: Any):
        built = make_collection(collection_id, **extra).model_copy(
            update={"tenant_id": self.tenant}
        )
        return self.collections.create(built)

    def share(self, collection_id: str, user_id: str, level=GrantLevel.VIEWER) -> None:
        self.collections.set_grant(collection_id, grant(user_id, level), updated_by=OWNER)

    def add(self, collection_id: str, ref: ItemRef, *, order_key: str | None = None):
        self.counter += 1
        return self.items.add_manual(
            collection_id, ref, order_key=order_key or f"k{self.counter:04d}", actor=OWNER
        )

    def service(self, *, should_stop=lambda: False, page_size: int = 2, **overrides):
        parts = {
            "items": self.items,
            "collections": self.collections,
            "covers": ConditionalCoverFallback(self.collections),
            "favorites": self.favorites,
        }
        parts.update(overrides)
        return LifecycleService(self.tenant, should_stop=should_stop, page_size=page_size, **parts)

    def owner_of(self, collection_id: str) -> Owner:
        found = self.collections.get(collection_id)
        assert found is not None
        return found.owner

    def item_keys(self, collection_id: str) -> list[str]:
        out, token = [], None
        while True:
            page = self.items.list(collection_id, limit=100, token=token)
            out += [i.ref_key for i in page.items]
            token = page.next_token
            if token is None:
                return sorted(out)

    def grantees(self, collection_id: str) -> set[str]:
        found = self.collections.get(collection_id)
        assert found is not None
        return {*found.grants.users, *found.grants.teams}


def user_owner(user_id: str) -> Owner:
    return Owner(kind=OwnerKind.USER, id=user_id)


def team_owner(team_id: str) -> Owner:
    return Owner(kind=OwnerKind.TEAM, id=team_id)


def tenant_owner(tenant: str = TENANT) -> Owner:
    return Owner(kind=OwnerKind.TENANT, id=tenant)


def team_grant(collection_id: str, tables: Tables, team_id: str = TEAM) -> None:
    from domain.models import Grant

    tables.collections.set_grant(
        collection_id,
        Grant(
            grantee_kind=GranteeKind.TEAM,
            grantee_id=team_id,
            level=GrantLevel.EDITOR,
            granted_by=OWNER,
        ),
        updated_by=OWNER,
    )
