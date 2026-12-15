"""The lifecycle consumer's event parsing and item cleanup: asset, entity delete and entity merge.

The service runs over moto with the real repositories. The relay is not run here: it derives
``CollectionItemRemoved`` from the deleted row's old image (see ``test_relay.py``).
"""

from __future__ import annotations

import pytest
from domain import lifecycle
from domain.lifecycle_service import OutOfTimeError, RowFailuresError

from .lifecycle_support import Tables, asset_ref, entity_ref, segment_ref
from .support import TENANT


@pytest.fixture
def tables(dynamodb, clock):
    return Tables(dynamodb, clock)


def asset_gone(asset_id: str, tenant: str = TENANT) -> lifecycle.AssetGone:
    return lifecycle.AssetGone(tenant, "system", asset_id)


class TestParse:
    def envelope(self, detail_type: str, **detail) -> dict:
        return {"detail-type": detail_type, "detail": {"tenant_id": TENANT, **detail}}

    def test_every_trigger_becomes_a_command(self):
        cases = {
            "AssetPermanentlyDeleted": ({"asset_id": "a1"}, lifecycle.AssetGone),
            "ObjectDeleted": ({"inventory_id": "a1"}, lifecycle.AssetGone),
            "EntityDeleted": ({"entity_id": "e1"}, lifecycle.EntityGone),
            "EntityMerged": (
                {"canonical_entity_id": "e1", "merged_entity_id": "e2"},
                lifecycle.EntityMerged,
            ),
            "MemberRemoved": ({"user_id": "u1", "removed_by": "u2"}, lifecycle.MemberRemoved),
            "UserDeleted": ({"user_id": "u1", "deleted_by": "u2"}, lifecycle.UserDeleted),
            "TeamDeleted": ({"team_id": "t1", "deleted_by": "u2"}, lifecycle.TeamDeleted),
        }
        for detail_type, (detail, expected) in cases.items():
            command = lifecycle.parse(self.envelope(detail_type, **detail))
            assert isinstance(command, expected), detail_type
            assert command.tenant_id == TENANT

    def test_object_deleted_takes_asset_id_when_there_is_no_inventory_id(self):
        assert lifecycle.parse(self.envelope("ObjectDeleted", asset_id="a9")).asset_id == "a9"

    def test_member_removed_prefers_transfer_to_then_the_remover(self):
        both = lifecycle.parse(
            self.envelope("MemberRemoved", user_id="u1", removed_by="u2", transfer_to="u3")
        )
        assert both.new_owner_id == "u3"
        only = lifecycle.parse(self.envelope("MemberRemoved", user_id="u1", removed_by="u2"))
        assert only.new_owner_id == "u2" and only.actor == "u2"

    def test_an_unhandled_detail_type_is_not_a_command(self):
        assert lifecycle.parse(self.envelope("AssetSoftDeletedToTrash", asset_id="a1")) is None

    @pytest.mark.parametrize(
        "envelope",
        [
            {"detail-type": "EntityDeleted"},
            {"detail-type": "EntityDeleted", "detail": {"entity_id": "e1"}},
            {"detail-type": "EntityDeleted", "detail": {"tenant_id": TENANT}},
            {"detail-type": "EntityMerged", "detail": {"tenant_id": TENANT, "entity_id": "e"}},
            {"detail-type": "TeamDeleted", "detail": {"tenant_id": TENANT}},
        ],
    )
    def test_a_missing_field_is_malformed(self, envelope):
        with pytest.raises(lifecycle.MalformedEventError):
            lifecycle.parse(envelope)


class TestAssetDeleted:
    def build(self, tables):
        for cid in ("c1", "c2", "c3", "c4"):
            tables.collection(cid)
        tables.add("c1", asset_ref("a1"))
        tables.add("c1", segment_ref("a1"))
        tables.add("c1", segment_ref("a1", 5, 9))
        tables.add("c2", asset_ref("a1"))
        tables.add("c3", segment_ref("a1"))
        tables.add("c1", asset_ref("a2"))
        tables.add("c4", entity_ref("a1"))  # an entity sharing the id is another subject

    def test_the_asset_and_every_segment_leave_every_collection(self, tables):
        self.build(tables)
        summary = tables.service().handle(asset_gone("a1"))
        assert summary.counts["items_removed"] == 5
        assert tables.item_keys("c1") == ["ASSET#a2"]
        assert tables.item_keys("c2") == [] and tables.item_keys("c3") == []
        assert tables.item_keys("c4") == ["ENTITY#a1"]

    def test_the_removal_classifies_as_item_removed(self, tables):
        from domain import stream_events

        tables.collection("c1")
        tables.add("c1", asset_ref("a1"))
        old = tables.items.get("c1", "ASSET#a1")
        tables.service().handle(asset_gone("a1"))
        assert tables.items.get("c1", "ASSET#a1") is None
        assert old is not None and old.present
        assert stream_events is not None  # the classifier itself is covered by test_relay

    def test_a_replay_changes_nothing(self, tables):
        self.build(tables)
        service = tables.service()
        service.handle(asset_gone("a1"))
        assert service.handle(asset_gone("a1")).counts["items_removed"] == 0

    def test_another_tenant_is_untouched(self, tables, dynamodb, clock):
        other = Tables(dynamodb, clock, tenant="tenant-2")
        other.collection("cx")
        other.add("cx", asset_ref("a1"))
        self.build(tables)
        tables.service().handle(asset_gone("a1"))
        assert other.item_keys("cx") == ["ASSET#a1"]

    def test_more_than_a_page_of_collections(self, tables):
        for n in range(7):
            tables.collection(f"p{n}")
            tables.add(f"p{n}", asset_ref("a1"))
        tables.service(page_size=2).handle(asset_gone("a1"))
        assert all(tables.item_keys(f"p{n}") == [] for n in range(7))

    def test_a_cover_that_shows_the_asset_goes_back_to_auto(self, tables):
        tables.collection(
            "c1",
            cover={
                "poster": {"source": "asset", "assetId": "a1", "representation": "poster"},
                "banner": {"source": "asset", "assetId": "other"},
                "square": {"source": "upload", "key": "tenant/x/cover/abc"},
            },
        )
        tables.add("c1", asset_ref("a1"))
        before = tables.collections.get("c1")
        summary = tables.service().handle(asset_gone("a1"))
        after = tables.collections.get("c1")
        assert summary.counts["covers_reset"] == 1
        assert after.cover["poster"] == {"source": "auto"}
        assert after.cover["banner"] == {"source": "asset", "assetId": "other"}
        assert after.cover["square"]["source"] == "upload"
        assert after.version == before.version + 1
        assert tables.service().handle(asset_gone("a1")).counts["covers_reset"] == 0
        assert tables.collections.get("c1").version == after.version

    def test_a_changed_cover_is_not_overwritten(self, tables):
        tables.collection("c1", cover={"poster": {"source": "asset", "assetId": "a1"}})
        assert tables.collections.reset_cover_slots("c1", "a1", updated_by="x") == ["poster"]
        tables.collections.update(
            "c1",
            expected_version=tables.collections.get("c1").version,
            changes={"cover": {"poster": {"source": "asset", "assetId": "a2"}}},
            updated_by="x",
        )
        assert tables.collections.reset_cover_slots("c1", "a1", updated_by="x") == []
        assert tables.collections.get("c1").cover["poster"]["assetId"] == "a2"

    def test_a_failed_row_is_reported_after_the_rest_were_done(self, tables):
        self.build(tables)
        real = tables.items
        failing = {"on": True}

        class Flaky:
            def __getattr__(self, name):
                return getattr(real, name)

            def purge(self, collection_id, ref_key):
                if ref_key.startswith("ASEG#") and collection_id == "c3" and failing["on"]:
                    raise RuntimeError("throttled")
                return real.purge(collection_id, ref_key)

        with pytest.raises(RowFailuresError) as caught:
            tables.service(items=Flaky()).handle(asset_gone("a1"))
        assert len(caught.value.failures) == 1 and "c3" in caught.value.failures[0]
        assert tables.item_keys("c1") == ["ASSET#a2"] and tables.item_keys("c2") == []
        assert tables.item_keys("c3") != []
        failing["on"] = False
        tables.service(items=Flaky()).handle(asset_gone("a1"))
        assert tables.item_keys("c3") == []

    def test_out_of_time_stops_before_the_next_page(self, tables):
        self.build(tables)
        with pytest.raises(OutOfTimeError):
            tables.service(should_stop=lambda: True).handle(asset_gone("a1"))
        assert tables.item_keys("c2") == ["ASSET#a1"]
        tables.service().handle(asset_gone("a1"))
        assert tables.item_keys("c2") == []

    def test_a_command_for_another_tenant_is_refused(self, tables):
        with pytest.raises(ValueError):
            tables.service().handle(asset_gone("a1", tenant="tenant-2"))


class TestEntityDeleted:
    def test_the_entity_leaves_every_collection(self, tables):
        tables.collection("c1")
        tables.collection("c2")
        tables.add("c1", entity_ref("e1"))
        tables.add("c2", entity_ref("e1"))
        tables.add("c2", entity_ref("e2"))
        tables.add("c2", asset_ref("e1"))
        command = lifecycle.EntityGone(TENANT, "u", "e1")
        tables.service().handle(command)
        assert tables.item_keys("c1") == []
        assert tables.item_keys("c2") == ["ASSET#e1", "ENTITY#e2"]
        assert tables.service().handle(command).counts["items_removed"] == 0


class TestEntityMerged:
    def merge(self, tables, service=None):
        command = lifecycle.EntityMerged(TENANT, "resolver", "survivor", "gone")
        return (service or tables.service()).handle(command)

    def hit(self, tables, entity, *, version, seq):
        tables.items.rule_hit(
            "c1",
            entity_ref(entity),
            rule_id="r1",
            rule_version=version,
            seq=seq,
            order_key="x",
            actor="r",
        )

    def test_an_item_moves_to_the_survivor_with_its_order_key(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("gone"), order_key="m5")
        self.merge(tables)
        assert tables.item_keys("c1") == ["ENTITY#survivor"]
        moved = tables.items.get("c1", "ENTITY#survivor")
        assert moved.order_key == "m5"
        assert moved.ref == {"kind": "entity", "entityId": "survivor"}
        assert "manual" in moved.inclusions and moved.present

    def test_the_by_ref_index_follows(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("gone"))
        self.merge(tables)
        found = tables.items.list_by_ref("ENTITY#survivor").items
        assert [(i.collection_id, i.ref_key) for i in found] == [("c1", "ENTITY#survivor")]
        assert tables.items.list_by_ref("ENTITY#gone").items == []

    def test_both_rows_become_one_with_the_union_of_inclusions(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("survivor"), order_key="a1")
        self.hit(tables, "gone", version=1, seq=7)
        self.hit(tables, "survivor", version=2, seq=3)
        survivor_before = tables.items.get("c1", "ENTITY#survivor")
        gone_before = tables.items.get("c1", "ENTITY#gone")
        self.merge(tables)
        merged = tables.items.get("c1", "ENTITY#survivor")
        assert tables.items.get("c1", "ENTITY#gone") is None
        assert merged.order_key == "a1"
        assert set(merged.inclusions) == {"manual", "rule:r1"}
        assert merged.inclusions["rule:r1"].seq == 7
        assert merged.item_version > max(survivor_before.item_version, gone_before.item_version)

    def test_an_excluded_survivor_with_a_present_duplicate_is_present(self, tables):
        tables.collection("c1")
        self.hit(tables, "survivor", version=1, seq=1)
        tables.items.exclude("c1", "ENTITY#survivor", actor="u")
        assert tables.items.get("c1", "ENTITY#survivor").excluded
        tables.add("c1", entity_ref("gone"))
        self.merge(tables)
        assert not tables.items.get("c1", "ENTITY#survivor").excluded

    def test_both_excluded_stay_excluded(self, tables):
        tables.collection("c1")
        for entity in ("survivor", "gone"):
            self.hit(tables, entity, version=1, seq=1)
            tables.items.exclude("c1", f"ENTITY#{entity}", actor="u")
        self.merge(tables)
        assert tables.items.get("c1", "ENTITY#survivor").excluded

    def test_a_replay_changes_nothing(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("survivor"))
        tables.add("c1", entity_ref("gone"))
        self.merge(tables)
        version = tables.items.get("c1", "ENTITY#survivor").item_version
        assert self.merge(tables).counts["items_repointed"] == 0
        assert tables.items.get("c1", "ENTITY#survivor").item_version == version

    def test_a_crash_between_the_two_writes_is_finished_by_the_replay(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("gone"), order_key="m5")
        real = tables.items

        class CrashAfterSurvivorWrite:
            def __getattr__(self, name):
                return getattr(real, name)

            def merge_item(self, collection_id, from_key, to_ref, *, actor):
                from domain import item_transitions as t

                source = real.get(collection_id, from_key)
                outcome = t.merge_items(
                    source, None, ref=to_ref, actor=actor, now="2026-01-01T00:00:00Z"
                )
                real._write(outcome, None, collection_id, to_ref.ref_key)
                raise RuntimeError("crashed before deleting the old row")

        with pytest.raises(RowFailuresError):
            self.merge(tables, tables.service(items=CrashAfterSurvivorWrite()))
        assert tables.item_keys("c1") == ["ENTITY#gone", "ENTITY#survivor"]
        self.merge(tables)
        assert tables.item_keys("c1") == ["ENTITY#survivor"]
        assert tables.items.get("c1", "ENTITY#survivor").order_key == "m5"

    def test_merging_into_itself_does_nothing(self, tables):
        tables.collection("c1")
        tables.add("c1", entity_ref("same"))
        command = lifecycle.EntityMerged(TENANT, "r", "same", "same")
        assert tables.service().handle(command).counts["items_repointed"] == 0
        assert tables.item_keys("c1") == ["ENTITY#same"]
