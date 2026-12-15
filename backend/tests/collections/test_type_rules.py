"""A type's item rules on add (R-I9): allowed kinds, allowed media types and no duplicate assets,
through the real item service over a moto table. Only Assets is a stand-in."""

from __future__ import annotations

import pytest
from domain.errors import CollectionTypeNotFoundError
from domain.items_service import ItemsService
from domain.models import CollectionType, ItemKind
from domain.type_rules import CollectionTypeRules
from domain.types_service import TypeCatalog
from infra.aux_repositories import TypeRepository

from .items_support import (
    OWNER,
    World,
    asset,
    asset_key,
    caller,
    entity,
    pages,
    segment_key,
)
from .support import TABLE_NAME, TENANT

C = "c1"


class FakeMedia:
    """Assets' batch resolve: media type by asset id. An id that is not listed does not resolve."""

    def __init__(self, **types: str) -> None:
        self.types = types
        self.calls: list[list[str]] = []
        self.down = False

    def media_types(self, tenant_id, asset_ids):
        self.calls.append(list(asset_ids))
        if self.down:
            raise RuntimeError("assets unavailable")
        return {a: self.types.get(a) for a in asset_ids}


@pytest.fixture
def media():
    return FakeMedia(a1="audio", a2="audio", v1="video", a3="audio")


@pytest.fixture
def types(dynamodb, clock):
    return TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


def with_type(dynamodb, clock, types, media, **fields):
    """A world whose collection ``c1`` has a type with ``fields``."""
    types.create(
        CollectionType(
            tenant_id=TENANT, type_id="t", name="T", created_by="u", updated_by="u", **fields
        )
    )
    world = World(dynamodb, clock)
    rules = CollectionTypeRules(
        tenant_id=TENANT,
        collections=world.collections,
        types=TypeCatalog(types, TENANT),
        media=media,
        owner_refs=world.items,
    )
    world.service = ItemsService(
        world.items, world.service._access, world.searcher, type_rules=rules
    )  # noqa: SLF001
    world.create(C, type_id="t")
    return world


def me():
    return caller(OWNER)


def add(world, *refs):
    return {r.ref_key: r for r in world.service.add_items(me(), C, list(refs)).results}


class TestKinds:
    def test_only_the_listed_kinds_are_added(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, allowed_item_kinds=[ItemKind.ASSET])
        out = add(world, asset("a1"), pages("a1"), entity("e1"))
        assert out[asset_key("a1")].status == "added"
        refused = out[segment_key("a1")]
        assert (refused.status, refused.code) == ("failed", "ITEM_KIND_NOT_ALLOWED")
        assert "asset" in refused.message
        assert out["ENTITY#e1"].code == "ITEM_KIND_NOT_ALLOWED"
        assert world.items.get(C, "ENTITY#e1") is None

    def test_no_list_allows_every_kind(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media)
        assert {r.status for r in add(world, asset("a1"), pages("a1"), entity("e1")).values()} == {
            "added"
        }


class TestMediaTypes:
    def test_an_asset_of_another_type_is_refused_and_a_listed_one_added(
        self, dynamodb, clock, types, media
    ):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        out = add(world, asset("a1"), asset("v1"))
        assert out[asset_key("a1")].status == "added"
        assert out[asset_key("v1")].code == "MEDIA_TYPE_NOT_ALLOWED"
        assert "video" in out[asset_key("v1")].message

    def test_a_segment_is_checked_by_its_asset(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        assert add(world, pages("v1"))[segment_key("v1")].code == "MEDIA_TYPE_NOT_ALLOWED"
        assert add(world, pages("a1"))[segment_key("a1")].status == "added"

    def test_an_asset_that_does_not_resolve_is_refused(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        assert add(world, asset("ghost"))[asset_key("ghost")].code == "ASSET_NOT_RESOLVED"

    def test_one_batch_call_per_add_with_distinct_ids(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        add(world, asset("a1"), pages("a1"), asset("a2"))
        assert media.calls == [["a1", "a2"]]

    def test_entities_have_no_media_type_and_are_not_looked_up(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        assert add(world, entity("e1"))["ENTITY#e1"].status == "added"
        assert media.calls == []

    def test_no_media_types_means_no_lookup(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media)
        add(world, asset("v1"))
        assert media.calls == []

    def test_assets_being_down_fails_the_call_instead_of_allowing_on_a_guess(
        self, dynamodb, clock, types, media
    ):
        world = with_type(dynamodb, clock, types, media, allowed_media_types=["audio"])
        media.down = True
        with pytest.raises(RuntimeError):
            add(world, asset("a1"))
        assert world.items.get(C, asset_key("a1")) is None

    def test_kind_refusals_are_not_sent_to_assets(self, dynamodb, clock, types, media):
        world = with_type(
            dynamodb,
            clock,
            types,
            media,
            allowed_item_kinds=[ItemKind.ASSET],
            allowed_media_types=["audio"],
        )
        add(world, asset("a1"), pages("v1"))
        assert media.calls == [["a1"]]


class TestNoDuplicateAssets:
    def test_a_segment_of_a_held_asset_is_refused(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        add(world, asset("a1"))
        out = add(world, pages("a1"), pages("a2"))
        assert out[segment_key("a1")].code == "DUPLICATE_ASSET"
        assert out[segment_key("a2")].status == "added"

    def test_an_asset_whose_segment_is_held_is_refused(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        add(world, pages("a1"))
        assert add(world, asset("a1"))[asset_key("a1")].code == "DUPLICATE_ASSET"

    def test_two_references_to_one_asset_in_one_request_keep_the_first(
        self, dynamodb, clock, types, media
    ):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        out = add(world, asset("a1"), pages("a1"))
        assert out[asset_key("a1")].status == "added"
        assert out[segment_key("a1")].code == "DUPLICATE_ASSET"

    def test_adding_the_same_item_again_is_still_the_idempotent_skip(
        self, dynamodb, clock, types, media
    ):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        add(world, asset("a1"))
        assert add(world, asset("a1"))[asset_key("a1")].code == "ALREADY_A_MEMBER"

    def test_an_excluded_row_is_not_a_member(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        from domain.models import ItemKind as K
        from domain.models import ItemRef

        world.items.rule_hit(
            C,
            ItemRef(kind=K.ASSET, ref_key="ASSET#a1"),
            rule_id="r1",
            rule_version=1,
            seq=1,
            order_key="a5",
            actor="sys",
        )
        world.service.remove_items(me(), C, [asset_key("a1")])
        assert world.items.get(C, asset_key("a1")).excluded
        assert add(world, pages("a1"))[segment_key("a1")].status == "added"

    def test_without_the_flag_duplicates_are_allowed(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media)
        add(world, asset("a1"))
        assert add(world, pages("a1"))[segment_key("a1")].status == "added"

    def test_another_collection_holding_the_asset_does_not_count(
        self, dynamodb, clock, types, media
    ):
        world = with_type(dynamodb, clock, types, media, no_duplicate_assets=True)
        world.create("c2", type_id="t")
        world.service.add_items(me(), "c2", [asset("a1")])
        assert add(world, asset("a1"))[asset_key("a1")].status == "added"


class TestCollectionsAndTypes:
    def test_a_collection_whose_type_is_gone_refuses_the_add(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media)
        world.create("c3", type_id="vanished")
        with pytest.raises(CollectionTypeNotFoundError):
            world.service.add_items(me(), "c3", [asset("a1")])

    def test_the_default_type_allows_everything(self, dynamodb, clock, types, media):
        world = with_type(dynamodb, clock, types, media)
        world.create("c4")  # type_id "default", seeded on first use
        out = world.service.add_items(me(), "c4", [asset("v1"), entity("e1")]).results
        assert {r.status for r in out} == {"added"}
