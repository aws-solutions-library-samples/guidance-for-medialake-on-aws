"""Collections repository — DynamoDB single-table behaviour under moto.

These tests pin the **authoritative key contract** that the shipped custom
authorizer (``auth/custom_authorizer/resource_attributes.py``) already depends
on: core row ``SK=META#CORE``, asset members ``SK=ASSET#{id}``, and sharing held
in ``shared_with_users`` / ``shared_with_teams`` maps *on the core row*. If any
of these drift, Cedar silently stops resolving collection attributes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE = "test-collections"
TENANT = "tenant-1"
OWNER = "user-owner"


def _create_table(dynamodb):
    """Mirror the CDK table: PK/SK + GSI4 for the asset→collections lookup."""
    return dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        from infra.repositories import CollectionsRepository

        yield CollectionsRepository(TABLE, TENANT)


def _new_collection(collection_id="coll-1", **overrides):
    from domain.models import Collection, get_current_timestamp

    data = {
        "tenant_id": TENANT,
        "collection_id": collection_id,
        "name": "Q4 Campaign",
        "owner_id": OWNER,
        "created_at": get_current_timestamp(),
        "created_by": OWNER,
        "updated_at": get_current_timestamp(),
        "updated_by": OWNER,
    }
    data.update(overrides)
    return Collection(**data)


# --- core row + key contract ----------------------------------------------


class TestCoreRowContract:
    def test_core_row_uses_meta_core_sort_key(self, repo):
        """The authorizer reads SK=META#CORE — this must not drift."""
        repo.create_collection(_new_collection())
        raw = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE)
            .get_item(Key={"PK": f"TENANT#{TENANT}#COLLECTION#coll-1", "SK": "META#CORE"})
        )
        assert "Item" in raw
        assert raw["Item"]["owner_id"] == OWNER

    def test_round_trip(self, repo):
        repo.create_collection(_new_collection())
        fetched = repo.get_collection("coll-1")
        assert fetched.collection_id == "coll-1"
        assert fetched.name == "Q4 Campaign"
        assert fetched.owner_id == OWNER
        assert fetched.owner_team_id is None

    def test_missing_collection_raises(self, repo):
        from domain.errors import CollectionNotFoundError

        with pytest.raises(CollectionNotFoundError):
            repo.get_collection("nope")

    def test_find_returns_none_when_missing(self, repo):
        assert repo.find_collection("nope") is None

    def test_duplicate_id_rejected(self, repo):
        """An id collision is not a NAME conflict — the advice would be wrong."""
        from domain.errors import CollectionIdConflictError

        repo.create_collection(_new_collection())
        with pytest.raises(CollectionIdConflictError):
            repo.create_collection(_new_collection())

    def test_team_owned_collection_persists_owner_team_id(self, repo):
        repo.create_collection(_new_collection(owner_id=None, owner_team_id="team-9"))
        fetched = repo.get_collection("coll-1")
        assert fetched.owner_team_id == "team-9"
        assert fetched.owner_id is None


class TestSharingMaps:
    def test_sharing_maps_live_on_the_core_row(self, repo):
        """Authz source of truth: shared_with_users / shared_with_teams."""
        from domain.models import ShareGrant

        repo.create_collection(_new_collection())
        repo.update_collection(
            "coll-1",
            {
                "shared_with_users": {
                    "user-b": ShareGrant(
                        permission="editor", shared_by=OWNER, shared_at="t"
                    ).model_dump(mode="json")
                }
            },
        )
        fetched = repo.get_collection("coll-1")
        assert fetched.shared_with_users["user-b"].permission == "editor"

    def test_team_share_map(self, repo):
        from domain.models import ShareGrant

        repo.create_collection(_new_collection())
        repo.update_collection(
            "coll-1",
            {
                "shared_with_teams": {
                    "team-x": ShareGrant(
                        permission="viewer", shared_by=OWNER, shared_at="t"
                    ).model_dump(mode="json")
                }
            },
        )
        assert repo.get_collection("coll-1").shared_with_teams["team-x"].permission == "viewer"


class TestUpdateAndVersioning:
    def test_update_increments_version(self, repo):
        repo.create_collection(_new_collection())
        updated = repo.update_collection("coll-1", {"name": "Renamed"})
        assert updated.name == "Renamed"
        assert updated.version == 2

    def test_none_value_removes_attribute(self, repo):
        repo.create_collection(_new_collection(description="temp"))
        updated = repo.update_collection("coll-1", {"description": None})
        assert updated.description == ""

    def test_optimistic_lock_conflict(self, repo):
        """A stale version is a 409 conflict, not a 404.

        Reporting a live-but-stale collection as NOT_FOUND would send the caller
        looking for a deletion that never happened.
        """
        from domain.errors import VersionConflictError

        repo.create_collection(_new_collection())
        with pytest.raises(VersionConflictError):
            repo.update_collection("coll-1", {"name": "x"}, expected_version=99)

    def test_missing_collection_update_is_not_found(self, repo):
        from domain.errors import CollectionNotFoundError

        with pytest.raises(CollectionNotFoundError):
            repo.update_collection("ghost", {"name": "x"})


class TestSoftDeleteLifecycle:
    def test_soft_delete_hides_from_reads(self, repo):
        from domain.errors import CollectionNotFoundError

        repo.create_collection(_new_collection())
        repo.soft_delete_collection("coll-1", OWNER)
        with pytest.raises(CollectionNotFoundError):
            repo.get_collection("coll-1")

    def test_soft_deleted_readable_with_flag_and_has_purge_date(self, repo):
        repo.create_collection(_new_collection())
        repo.soft_delete_collection("coll-1", OWNER)
        deleted = repo.get_collection("coll-1", include_deleted=True)
        assert deleted.status == "deleted"
        assert deleted.scheduled_purge_at
        assert deleted.deleted_by == OWNER

    def test_recover_restores(self, repo):
        repo.create_collection(_new_collection())
        repo.soft_delete_collection("coll-1", OWNER)
        recovered = repo.recover_collection("coll-1", OWNER)
        assert recovered.status == "active"
        assert recovered.deleted_at is None
        assert repo.get_collection("coll-1").collection_id == "coll-1"

    def test_hard_delete_removes_all_child_items(self, repo):
        from domain.models import CollectionItem

        repo.create_collection(_new_collection())
        repo.add_item(
            CollectionItem(
                tenant_id=TENANT,
                collection_id="coll-1",
                ref={"kind": "asset", "assetId": "a-1"},
                ref_key="ASSET#a-1",
            )
        )
        deleted = repo.hard_delete_collection("coll-1")
        assert deleted == 2  # core row + item
        assert repo.find_collection("coll-1") is None


# --- item membership + GSI4 ------------------------------

_RANGE = {
    "kind": "time_range",
    "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 3, "rate": 1}},
}
_SEGMENT_KEY = "ASEG#{asset}#T#0000000002000000#0000000005000000"


class TestItemMembership:
    def _item(self, asset_id="a-1", collection_id="coll-1", *, segment=False, **kw):
        from domain.models import CollectionItem

        if segment:
            ref = {"kind": "asset_segment", "assetId": asset_id, "extent": _RANGE}
            key = _SEGMENT_KEY.format(asset=asset_id)
        else:
            ref = {"kind": "asset", "assetId": asset_id}
            key = f"ASSET#{asset_id}"
        return CollectionItem(
            tenant_id=TENANT, collection_id=collection_id, ref=ref, ref_key=key, **kw
        )

    def test_add_and_list(self, repo):
        repo.create_collection(_new_collection())
        assert repo.add_item(self._item("a-1")) is True
        assert repo.add_item(self._item("a-2")) is True
        items, cursor = repo.list_items("coll-1")
        assert {i.ref_key for i in items} == {"ASSET#a-1", "ASSET#a-2"}
        assert {i.asset_id for i in items} == {"a-1", "a-2"}
        assert cursor is None

    def test_a_region_item_is_stored_and_read_back(self, repo):
        """A region's box is fractional; DynamoDB has no float type (found deployed)."""
        from domain.models import CollectionItem

        from shared_utilities.refs import parse_ref, ref_key

        repo.create_collection(_new_collection())
        ref = {
            "kind": "asset_segment",
            "assetId": "a-1",
            "extent": {
                "kind": "region",
                "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.5},
            },
        }
        key = ref_key(parse_ref(ref))
        item = CollectionItem(tenant_id=TENANT, collection_id="coll-1", ref=ref, ref_key=key)
        assert repo.add_item(item) is True
        items, _ = repo.list_items("coll-1")
        assert [i.ref_key for i in items] == [key]
        assert ref_key(parse_ref(items[0].ref)) == key
        assert items[0].ref["extent"]["box"]["x"] == 0.125

    def test_add_is_idempotent_per_key(self, repo):
        repo.create_collection(_new_collection())
        assert repo.add_item(self._item("a-1")) is True
        assert repo.add_item(self._item("a-1")) is False
        # A segment of the same asset is a DIFFERENT item.
        assert repo.add_item(self._item("a-1", segment=True)) is True
        assert len(repo.list_all_items("coll-1")) == 2

    def test_item_uses_item_sort_key(self, repo):
        repo.create_collection(_new_collection())
        repo.add_item(self._item("a-1"))
        repo.add_item(self._item("a-1", segment=True))
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        pk = f"TENANT#{TENANT}#COLLECTION#coll-1"
        assert "Item" in table.get_item(Key={"PK": pk, "SK": "ITEM#ASSET#a-1"})
        assert "Item" in table.get_item(
            Key={"PK": pk, "SK": f"ITEM#{_SEGMENT_KEY.format(asset='a-1')}"}
        )

    def test_an_item_must_name_an_owning_asset(self, repo):
        from domain.models import CollectionItem

        with pytest.raises(ValueError):
            repo.add_item(
                CollectionItem(
                    tenant_id=TENANT,
                    collection_id="coll-1",
                    ref={"kind": "entity", "entityId": "e"},
                    ref_key="ENTITY#e",
                )
            )

    def test_remove(self, repo):
        repo.create_collection(_new_collection())
        repo.add_item(self._item("a-1"))
        assert repo.remove_item("coll-1", "ASSET#a-1") is True
        assert repo.remove_item("coll-1", "ASSET#a-1") is False

    def test_gsi4_reverse_lookup_finds_every_item_the_asset_owns(self, repo):
        """This is why GSI4 exists — purge cleanup needs every row an asset owns,
        and with segments one asset owns several per collection."""
        repo.create_collection(_new_collection("coll-1"))
        repo.create_collection(_new_collection("coll-2"))
        repo.add_item(self._item("shared", "coll-1"))
        repo.add_item(self._item("shared", "coll-1", segment=True))
        repo.add_item(self._item("shared", "coll-2"))
        repo.add_item(self._item("other", "coll-2"))
        pairs = repo.find_items_for_asset("shared")
        assert sorted(pairs) == [
            ("coll-1", _SEGMENT_KEY.format(asset="shared")),
            ("coll-1", "ASSET#shared"),
            ("coll-2", "ASSET#shared"),
        ]
        assert set(repo.find_collections_for_asset("shared")) == {"coll-1", "coll-2"}

    def test_gsi4_lookup_empty_for_unknown_asset(self, repo):
        assert repo.find_items_for_asset("ghost") == []
        assert repo.find_collections_for_asset("ghost") == []

    def test_rule_added_keys_exclude_manual(self, repo):
        repo.create_collection(_new_collection())
        repo.add_item(self._item("manual-1", added_via="manual"))
        repo.add_item(self._item("rule-1", added_via="rule"))
        assert repo.list_rule_added_item_keys("coll-1") == {"ASSET#rule-1"}
        assert repo.list_all_item_keys("coll-1") == {"ASSET#manual-1", "ASSET#rule-1"}

    def test_play_order_is_position_then_key(self, repo):
        repo.create_collection(_new_collection())
        repo.add_item(self._item("c", position=2048))
        repo.add_item(self._item("a", position=1024))
        repo.add_item(self._item("b", position=1024))
        assert [i.ref_key for i in repo.list_all_items("coll-1")] == [
            "ASSET#a",
            "ASSET#b",
            "ASSET#c",
        ]
        assert repo.max_position("coll-1") == 2048
        assert repo.set_position("coll-1", "ASSET#c", 512) is True
        assert [i.ref_key for i in repo.list_all_items("coll-1")][0] == "ASSET#c"
        assert repo.set_position("coll-1", "ASSET#ghost", 1) is False

    def test_replace_keeps_the_position_and_is_atomic(self, repo):
        repo.create_collection(_new_collection())
        repo.add_item(self._item("a-1", segment=True, position=3072))
        wider = {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 1, "rate": 1},
                "duration": {"value": 5, "rate": 1},
            },
        }
        from domain.models import CollectionItem

        replacement = CollectionItem(
            tenant_id=TENANT,
            collection_id="coll-1",
            ref={"kind": "asset_segment", "assetId": "a-1", "extent": wider},
            ref_key="ASEG#a-1#T#0000000001000000#0000000006000000",
            position=3072,
        )
        assert repo.put_item_replacing(replacement, _SEGMENT_KEY.format(asset="a-1")) is True
        items = repo.list_all_items("coll-1")
        assert [i.ref_key for i in items] == ["ASEG#a-1#T#0000000001000000#0000000006000000"]
        assert items[0].position == 3072
        # The old row is gone, so a second replace of it finds nothing to replace.
        assert repo.put_item_replacing(replacement, _SEGMENT_KEY.format(asset="a-1")) is False

    def test_counts_adjust_atomically(self, repo):
        repo.create_collection(_new_collection())
        repo.adjust_counts("coll-1", asset_delta=5)
        repo.adjust_counts("coll-1", asset_delta=-2)
        assert repo.get_collection("coll-1").asset_count == 3

    def test_count_adjustment_on_missing_collection_is_swallowed(self, repo):
        # Counts are an optimistic cache; a miss must not raise.
        repo.adjust_counts("ghost", asset_delta=1)


# --- exclusions (the hybrid-collection fix) -------------------------------


class TestRuleExclusions:
    def test_add_list_remove(self, repo):
        from domain.models import RuleExclusion

        repo.create_collection(_new_collection())
        repo.add_exclusion(
            RuleExclusion(tenant_id=TENANT, collection_id="coll-1", ref_key="ASSET#a-1")
        )
        assert repo.list_exclusions("coll-1") == {"ASSET#a-1"}
        repo.remove_exclusion("coll-1", "ASSET#a-1")
        assert repo.list_exclusions("coll-1") == set()

    def test_no_exclusions_by_default(self, repo):
        repo.create_collection(_new_collection())
        assert repo.list_exclusions("coll-1") == set()


# --- rules ----------------------------------------------------------------


class TestRules:
    def _rule(self, rule_id="rule-1"):
        from domain.models import CollectionRule, RuleCondition

        return CollectionRule(
            tenant_id=TENANT,
            collection_id="coll-1",
            rule_id=rule_id,
            name="Marketing videos",
            conditions=[
                RuleCondition(field="metadata.department", operator="equals", value="Marketing")
            ],
        )

    def test_put_get_list_delete(self, repo):
        repo.create_collection(_new_collection())
        repo.put_rule(self._rule())
        fetched = repo.get_rule("coll-1", "rule-1")
        assert fetched is not None
        assert fetched.conditions[0].value == "Marketing"
        assert len(repo.list_rules("coll-1")) == 1
        assert repo.delete_rule("coll-1", "rule-1") is True
        assert repo.delete_rule("coll-1", "rule-1") is False

    def test_get_missing_rule_returns_none(self, repo):
        assert repo.get_rule("coll-1", "ghost") is None


# --- favorites ------------------------------------------------------------


class TestFavorites:
    def test_add_check_list_remove(self, repo):
        from domain.models import CollectionFavorite

        repo.add_favorite(
            CollectionFavorite(
                tenant_id=TENANT,
                user_id=OWNER,
                collection_id="coll-1",
                favorited_at="2026-01-01T00:00:00Z",
            )
        )
        assert repo.is_favorite(OWNER, "coll-1") is True
        assert [f.collection_id for f in repo.list_favorites(OWNER)] == ["coll-1"]
        repo.remove_favorite(OWNER, "coll-1")
        assert repo.is_favorite(OWNER, "coll-1") is False

    def test_favorites_sorted_most_recent_first(self, repo):
        from domain.models import CollectionFavorite

        for cid, ts in (("old", "2026-01-01T00:00:00Z"), ("new", "2026-06-01T00:00:00Z")):
            repo.add_favorite(
                CollectionFavorite(
                    tenant_id=TENANT, user_id=OWNER, collection_id=cid, favorited_at=ts
                )
            )
        assert [f.collection_id for f in repo.list_favorites(OWNER)] == ["new", "old"]

    def test_favorites_are_per_user(self, repo):
        from domain.models import CollectionFavorite

        repo.add_favorite(
            CollectionFavorite(
                tenant_id=TENANT, user_id=OWNER, collection_id="coll-1", favorited_at="t"
            )
        )
        assert repo.is_favorite("someone-else", "coll-1") is False


# --- collection types -----------------------------------------------------


class TestCollectionTypes:
    def _type(self, type_id="campaign", **kw):
        from domain.models import CollectionType

        return CollectionType(
            tenant_id=TENANT, type_id=type_id, name=kw.pop("name", "Campaign"), **kw
        )

    def test_put_get_list_delete(self, repo):
        repo.put_collection_type(self._type())
        fetched = repo.get_collection_type("campaign")
        assert fetched is not None and fetched.name == "Campaign"
        assert len(repo.list_collection_types()) == 1
        assert repo.delete_collection_type("campaign") is True
        assert repo.delete_collection_type("campaign") is False

    def test_seed_is_idempotent(self, repo):
        assert repo.create_collection_type_if_absent(self._type("default")) is True
        assert repo.create_collection_type_if_absent(self._type("default")) is False

    def test_type_uses_meta_core_sort_key(self, repo):
        repo.put_collection_type(self._type())
        raw = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE)
            .get_item(Key={"PK": f"TENANT#{TENANT}#COLLECTION_TYPE#campaign", "SK": "META#CORE"})
        )
        assert "Item" in raw

    def test_types_sorted_by_name(self, repo):
        repo.put_collection_type(self._type("z", name="Zebra"))
        repo.put_collection_type(self._type("a", name="Alpha"))
        assert [t.name for t in repo.list_collection_types()] == ["Alpha", "Zebra"]


# --- hierarchy / listing --------------------------------------------------


class TestHierarchyQueries:
    def test_list_children_of_parent(self, repo):
        repo.create_collection(_new_collection("parent"))
        repo.create_collection(
            _new_collection("child-1", parent_collection_id="parent", name="Child 1")
        )
        repo.create_collection(
            _new_collection("child-2", parent_collection_id="parent", name="Child 2")
        )
        repo.create_collection(_new_collection("unrelated", name="Unrelated"))
        children = repo.list_children("parent")
        assert {c.collection_id for c in children} == {"child-1", "child-2"}

    def test_list_root_children(self, repo):
        repo.create_collection(_new_collection("root-1"))
        repo.create_collection(
            _new_collection("child", parent_collection_id="root-1", name="Child")
        )
        roots = repo.list_children(None)
        assert {c.collection_id for c in roots} == {"root-1"}

    def test_name_uniqueness_within_parent(self, repo):
        repo.create_collection(_new_collection("a", name="Same"))
        assert repo.name_exists_in_parent("Same", None) is True
        assert repo.name_exists_in_parent("same", None) is True  # case-insensitive
        assert repo.name_exists_in_parent("Different", None) is False

    def test_name_uniqueness_excludes_self(self, repo):
        repo.create_collection(_new_collection("a", name="Same"))
        assert repo.name_exists_in_parent("Same", None, exclude_id="a") is False

    def test_same_name_allowed_under_different_parents(self, repo):
        repo.create_collection(_new_collection("p1", name="P1"))
        repo.create_collection(_new_collection("c1", parent_collection_id="p1", name="Shared"))
        assert repo.name_exists_in_parent("Shared", None) is False

    def test_list_collections_excludes_soft_deleted(self, repo):
        repo.create_collection(_new_collection("a", name="A"))
        repo.create_collection(_new_collection("b", name="B"))
        repo.soft_delete_collection("b", OWNER)
        items, _ = repo.list_collections()
        assert {c.collection_id for c in items} == {"a"}

    def test_expired_soft_deleted_are_found(self, repo):
        repo.create_collection(_new_collection("a", name="A"))
        repo.soft_delete_collection("a", OWNER)
        # Not yet expired (purge date is 30 days out).
        assert repo.list_expired_soft_deleted() == []
        repo.update_collection("a", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})
        expired = repo.list_expired_soft_deleted()
        assert [c.collection_id for c in expired] == ["a"]


class TestParentChildrenIndex:
    """``list_children`` must query the overloaded GSI, not scan the tenant.

    The scan it replaced grew with the whole tenant rather than with one parent's
    children, so name-uniqueness got slower as an unrelated tenant grew.
    """

    def test_children_are_written_to_gsi5(self, repo):
        repo.create_collection(_new_collection("parent", name="Parent"))
        repo.create_collection(
            _new_collection("child", parent_collection_id="parent", name="Child")
        )
        raw = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE)
            .get_item(Key={"PK": f"TENANT#{TENANT}#COLLECTION#child", "SK": "META#CORE"})["Item"]
        )
        assert raw["GSI4PK"] == f"TENANT#{TENANT}#PARENT#parent"
        assert raw["GSI4SK"] == "COLLECTION#child"

    def test_root_children_use_the_root_sentinel(self, repo):
        """Root-level siblings must be one queryable group, not a scan."""
        repo.create_collection(_new_collection("root-1", name="Root"))
        raw = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE)
            .get_item(Key={"PK": f"TENANT#{TENANT}#COLLECTION#root-1", "SK": "META#CORE"})["Item"]
        )
        assert raw["GSI4PK"] == f"TENANT#{TENANT}#PARENT#ROOT"

    def test_moving_a_collection_repoints_its_index_entry(self, repo):
        """A stale index entry would check name-uniqueness against the old parent."""
        repo.create_collection(_new_collection("p1", name="P1"))
        repo.create_collection(_new_collection("p2", name="P2"))
        repo.create_collection(_new_collection("child", parent_collection_id="p1", name="Child"))
        assert [c.collection_id for c in repo.list_children("p1")] == ["child"]

        repo.update_collection("child", {"parent_collection_id": "p2"})
        assert repo.list_children("p1") == []
        assert [c.collection_id for c in repo.list_children("p2")] == ["child"]

    def test_moving_to_root_repoints_to_the_sentinel(self, repo):
        repo.create_collection(_new_collection("p1", name="P1"))
        repo.create_collection(_new_collection("child", parent_collection_id="p1", name="Child"))
        repo.update_collection("child", {"parent_collection_id": None})
        assert repo.list_children("p1") == []
        assert {c.collection_id for c in repo.list_children(None)} == {"p1", "child"}

    def test_soft_deleted_children_are_excluded(self, repo):
        """A deleted sibling must not block a name, nor be cascade-deleted twice."""
        repo.create_collection(_new_collection("parent", name="Parent"))
        repo.create_collection(
            _new_collection("child", parent_collection_id="parent", name="Child")
        )
        repo.soft_delete_collection("child", OWNER)
        assert repo.list_children("parent") == []

    def test_children_of_another_tenant_are_never_returned(self, repo):
        """Index keys are tenant-prefixed, so the query cannot cross tenants."""
        from infra.repositories import CollectionsRepository

        other = CollectionsRepository(TABLE, "tenant-other")
        other.create_collection(_new_collection("parent", name="Parent", tenant_id="tenant-other"))
        other.create_collection(
            _new_collection(
                "foreign-child",
                parent_collection_id="parent",
                name="Foreign",
                tenant_id="tenant-other",
            )
        )
        repo.create_collection(_new_collection("parent", name="Parent"))
        assert repo.list_children("parent") == []


class TestFilteredScansPageToFindMatches:
    """DynamoDB's Limit bounds items EXAMINED, not returned.

    With a FilterExpression a page can come back empty while matches remain
    further along, so a single-page scan under-reports. For the purge sweep that
    meant it could purge nothing at all on a table with many non-matching rows,
    leaving expired collections in place indefinitely.
    """

    def test_expired_purge_candidates_are_found_behind_non_matching_rows(self, repo):
        # Bury one expired collection behind many active ones so a single
        # examined page is very unlikely to contain it.
        for i in range(150):
            repo.create_collection(_new_collection(f"active-{i:03d}", name=f"Active {i}"))
        repo.create_collection(_new_collection("zzz-expired", name="Expired"))
        repo.soft_delete_collection("zzz-expired", OWNER)
        repo.update_collection("zzz-expired", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

        found = repo.list_expired_soft_deleted(limit=10)
        assert [c.collection_id for c in found] == ["zzz-expired"]

    def test_nothing_expired_returns_empty(self, repo):
        for i in range(20):
            repo.create_collection(_new_collection(f"active-{i:02d}", name=f"Active {i}"))
        assert repo.list_expired_soft_deleted(limit=10) == []

    def test_list_collections_fills_a_page_rather_than_returning_empty(self, repo):
        """An empty page with a cursor makes the dashboard widgets look empty."""
        for i in range(60):
            repo.create_collection(_new_collection(f"c-{i:03d}", name=f"C {i}"))
        # Soft-delete most of them so the active matches are sparse.
        for i in range(0, 55):
            repo.soft_delete_collection(f"c-{i:03d}", OWNER)

        page, _ = repo.list_collections(limit=5)
        assert len(page) == 5, "a sparse match set must still fill the page"


class TestOverloadedIndexDoesNotCollide:
    """One GSI serves both lookups; they must never see each other's rows.

    The table deliberately carries a single index. That only works because the two
    row types are disjoint and the partition values are namespaced by the
    ``#ASSET#`` / ``#PARENT#`` segment — if that ever stopped holding, cleanup
    would start "finding" collections and child listings would start returning
    membership rows.
    """

    def _member(self, collection_id, asset_id):
        from domain.models import CollectionItem

        return CollectionItem(
            tenant_id=TENANT,
            collection_id=collection_id,
            ref={"kind": "asset", "assetId": asset_id},
            ref_key=f"ASSET#{asset_id}",
        )

    def test_asset_lookup_never_returns_collections(self, repo):
        repo.create_collection(_new_collection("parent", name="Parent"))
        repo.create_collection(
            _new_collection("child", parent_collection_id="parent", name="Child")
        )
        repo.add_item(self._member("parent", "a-1"))
        assert repo.find_collections_for_asset("a-1") == ["parent"]

    def test_child_lookup_never_returns_membership_rows(self, repo):
        repo.create_collection(_new_collection("parent", name="Parent"))
        repo.create_collection(
            _new_collection("child", parent_collection_id="parent", name="Child")
        )
        repo.add_item(self._member("parent", "a-1"))
        assert [c.collection_id for c in repo.list_children("parent")] == ["child"]

    def test_an_asset_id_equal_to_a_collection_id_still_does_not_collide(self, repo):
        """The namespacing segment keeps these apart, not the id values."""
        shared_id = "same-id"
        repo.create_collection(_new_collection(shared_id, name="Parent"))
        repo.create_collection(
            _new_collection("child", parent_collection_id=shared_id, name="Child")
        )
        repo.add_item(self._member(shared_id, shared_id))

        assert repo.find_collections_for_asset(shared_id) == [shared_id]
        assert [c.collection_id for c in repo.list_children(shared_id)] == ["child"]

    def test_the_table_has_exactly_one_index(self, repo):
        """A second GSI should be a deliberate decision, not a drive-by."""
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        indexes = {gsi["IndexName"] for gsi in (table.global_secondary_indexes or [])}
        assert indexes == {"GSI4"}, f"expected one overloaded index, found {indexes}"
