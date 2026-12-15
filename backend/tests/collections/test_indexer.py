"""The Collections indexer, against a fake OpenSearch and rows the real repositories wrote.

The fake keeps documents with external-version semantics (a write must carry a version
above the stored one, a delete leaves a tombstone), so ordering, stale-write and delete
behaviour are the real rules, not the test's guess.

Every stream record here comes from ``stream_support.World``: the repositories write rows to
moto, and the record carries the rows read back. A hand-built camelCase row once let the indexer
read attributes the repositories never store; this suite cannot be satisfied by that mistake.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from infra.index_writer import IndexWriter
from infra.stream_indexer import process_batch

from .stream_support import (
    COLL,
    ITEMS,
    FakeOpenSearch,
    World,
    asset,
    entity,
    record,
    segment,
    seq,
)
from .support import TENANT

T = TENANT


def _mappings() -> dict[str, dict]:
    """The strict index mappings, read from the infra constants the stack deploys."""
    infra = str(Path(__file__).resolve().parents[3] / "infra")
    sys.path.insert(0, infra)
    try:
        from constants import OpenSearch
    finally:
        sys.path.remove(infra)
    return {
        COLL: OpenSearch.COLLECTIONS_MAPPING["properties"],
        ITEMS: OpenSearch.COLLECTION_ITEMS_MAPPING["properties"],
    }


@pytest.fixture
def os_client() -> FakeOpenSearch:
    return FakeOpenSearch()


@pytest.fixture
def writer(os_client: FakeOpenSearch) -> IndexWriter:
    return IndexWriter(os_client, COLL, ITEMS)


@pytest.fixture
def world(dynamodb, clock) -> World:
    return World(dynamodb, clock)


@pytest.fixture
def other_world(dynamodb, clock) -> World:
    return World(dynamodb, clock, tenant="tenant-2")


def index_rows(world: World, writer: IndexWriter, *pairs: tuple[str, str | None]) -> None:
    """Index the current rows of ``(collection_id, ref_key or None)`` pairs."""
    records = [record(world.core_row(c) if r is None else world.item_row(c, r)) for c, r in pairs]
    assert process_batch(records, writer).failed == []


class TestProjection:
    def test_core_row_becomes_a_collection_document(self, world, os_client, writer):
        world.create("p1")
        rec = world.create("c1", parent="p1", name="Example", description="d")
        out = process_batch([rec], writer)
        assert out.failed == [] and out.indexed == 1
        row = world.core_row("c1")
        assert os_client.core(T, "c1") == {
            "tenantId": T,
            "collectionId": "c1",
            "name": "Example",
            "description": "d",
            "owner": {"kind": "user", "id": "u-owner"},
            "parentId": "p1",
            "path": ["p1"],
            "pathVersion": 0,
            "typeId": "default",
            "status": "active",
            "createdAt": row["created_at"],
            "createdBy": "u-owner",
            "updatedAt": row["updated_at"],
            "updatedBy": "u-owner",
            "version": 1,
        }

    def test_every_document_field_is_a_field_of_the_strict_mapping(self, world, os_client, writer):
        world.create("p")
        world.collections.soft_delete("p", deleted_by="u9")
        world.create("c", parent="p")
        world.add_item("c", asset())
        index_rows(world, writer, ("p", None), ("c", None), ("c", "ASSET#a1"))
        mappings = _mappings()
        assert len(os_client.docs) == 3
        for (index, _), doc in os_client.docs.items():
            assert set(doc) <= set(mappings[index]), (index, set(doc) - set(mappings[index]))

    def test_a_deleted_collection_carries_its_deletion(self, world, os_client, writer):
        world.create("c1")
        rec = world.change("c1", lambda: world.collections.soft_delete("c1", deleted_by="u9"))
        process_batch([rec], writer)
        doc = os_client.core(T, "c1")
        assert doc["status"] == "deleted" and doc["deletedAt"] and doc["version"] == 2

    def test_no_access_data_reaches_either_document(self, world, os_client, writer):
        world.create("c1")
        world.add_item("c1", asset())
        index_rows(world, writer, ("c1", None), ("c1", "ASSET#a1"))
        for doc in os_client.docs.values():
            assert "grants" not in doc and "readable_by" not in doc

    def test_an_item_row_becomes_an_item_document(self, world, os_client, writer):
        world.create("c1")
        seg = segment("a2", 10, 20)
        world.add_item("c1", seg, order_key="q")
        world.items.rule_hit(
            "c1", seg, rule_id="r1", rule_version=3, seq=9, order_key="q", actor="sys"
        )
        index_rows(world, writer, ("c1", None), ("c1", seg.ref_key))
        row = world.item_row("c1", seg.ref_key)
        doc = os_client.item(T, "c1", seg.ref_key)
        assert doc == {
            "tenantId": T,
            "collectionId": "c1",
            "path": [],
            "refKey": seg.ref_key,
            "refId": "a2",
            "kind": "asset_segment",
            "orderKey": "q",
            "inclusions": row["inclusions"],
            "excluded": False,
            "itemVersion": row["item_version"],
        }
        assert set(doc["inclusions"]) == {"manual", "rule:r1"}
        assert doc["itemVersion"] >= 2

    def test_an_excluded_item_is_indexed_as_excluded(self, world, os_client, writer):
        world.create("c1")
        world.items.rule_hit(
            "c1", asset(), rule_id="r1", rule_version=1, seq=1, order_key="m", actor="sys"
        )
        world.items.exclude("c1", "ASSET#a1", actor="u1")
        index_rows(world, writer, ("c1", None), ("c1", "ASSET#a1"))
        assert os_client.item(T, "c1", "ASSET#a1")["excluded"] is True

    def test_item_takes_the_path_from_the_core_row_of_the_same_batch(
        self, world, os_client, writer
    ):
        world.create("r")
        world.create("p", parent="r")
        world.create("c1", parent="p")
        item = world.add_item("c1", entity("e1"))
        process_batch([record(world.core_row("c1")), item], writer)
        doc = os_client.item(T, "c1", "ENTITY#e1")
        assert doc["path"] == ["r", "p"] and doc["refId"] == "e1" and doc["kind"] == "entity"

    def test_item_takes_the_path_from_the_indexed_collection(self, world, os_client, writer):
        world.create("r")
        world.create("c1", parent="r")
        index_rows(world, writer, ("c1", None))
        out = process_batch([world.add_item("c1", asset("a9"))], writer)
        assert out.failed == []
        assert os_client.item(T, "c1", "ASSET#a9")["path"] == ["r"]

    def test_item_of_an_unindexed_collection_retries(self, world, os_client, writer):
        world.create("c1")
        rec = world.add_item("c1", asset())
        assert process_batch([rec], writer).failed == [seq(rec)]
        assert os_client.docs == {}

    def test_every_write_is_routed_to_its_tenant(self, world, other_world, os_client, writer):
        process_batch([world.create("c1"), other_world.create("c9")], writer)
        other_world.add_item("c9", asset())
        index_rows(other_world, writer, ("c9", "ASSET#a1"))
        assert sorted(set(os_client.routings)) == [T, "tenant-2"]
        assert os_client.core("tenant-2", "c9")["tenantId"] == "tenant-2"
        assert os_client.item("tenant-2", "c9", "ASSET#a1")["tenantId"] == "tenant-2"

    def test_a_tenant_attribute_that_disagrees_with_the_key_fails_the_record(
        self, world, os_client, writer
    ):
        world.create("c1")
        rec = record({**world.core_row("c1"), "tenant_id": "other"})
        assert process_batch([rec], writer).failed == [seq(rec)]
        assert os_client.docs == {}

    @pytest.mark.parametrize(
        "damage",
        [{"version": "x"}, {"version": True}, {"PK": "COLLECTION#c1"}, {"SK": "RULE#r"}],
    )
    def test_an_unprocessable_record_is_reported_not_dropped(
        self, world, os_client, writer, damage
    ):
        world.create("c1")
        rec = record({**world.core_row("c1"), **damage})
        assert process_batch([rec], writer).failed == [seq(rec)]

    @pytest.mark.parametrize("event", ["INSERT", "REMOVE"])
    def test_a_collection_type_row_is_skipped_without_an_error(
        self, world, os_client, writer, caplog, event
    ):
        type_row = {"PK": "TENANT#t#COLLECTION_TYPE#default", "SK": "META#CORE", "name": "x"}
        rec = record(type_row)
        if event == "REMOVE":
            rec["eventName"] = "REMOVE"
            rec["dynamodb"]["OldImage"] = rec["dynamodb"].pop("NewImage")
        with caplog.at_level("DEBUG"):
            outcome = process_batch([rec], writer)
        assert outcome.failed == [] and outcome.skipped == 1
        assert os_client.docs == {}
        assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING")]

    def test_an_item_row_in_the_old_camel_case_shape_is_refused(self, world, writer):
        """Only the attribute names the repositories store are read."""
        world.create("c1")
        row = world.core_row("c1")
        camel = {
            "PK": row["PK"],
            "SK": "ITEM#ASSET#a1",
            "itemVersion": 1,
            "orderKey": "m",
            "kind": "asset",
        }
        rec = record(camel)
        assert process_batch([rec], writer).failed == [seq(rec)]

    def test_a_record_without_a_sequence_number_is_an_error(self, world, writer):
        rec = world.create("c1")
        del rec["dynamodb"]["SequenceNumber"]
        with pytest.raises(ValueError):
            process_batch([rec], writer)

    def test_lag_is_the_age_of_the_oldest_record(self, world, writer):
        a, b = world.create("a"), world.create("b")
        a["dynamodb"]["ApproximateCreationDateTime"] = 900.0
        b["dynamodb"]["ApproximateCreationDateTime"] = 950.0
        assert process_batch([a, b], writer, now=1000.0).max_lag_seconds == 100.0


class TestOrdering:
    def test_a_stale_write_loses(self, world, os_client, writer):
        old = world.create("c1")
        new = world.rename("c1", "new")
        process_batch([new], writer)
        out = process_batch([old], writer)
        assert out.failed == [] and out.stale == 1 and out.indexed == 0
        assert os_client.core(T, "c1")["name"] == "new"

    def test_out_of_order_in_one_batch_keeps_the_highest_version(self, world, os_client, writer):
        world.create("c1")
        first = world.rename("c1", "two")
        second = world.rename("c1", "three")
        assert process_batch([second, first], writer).failed == []
        assert os_client.core(T, "c1")["name"] == "three"

    def test_an_equal_version_is_a_no_op(self, world, os_client, writer):
        world.create("c1")
        rec = world.rename("c1", "a")
        process_batch([rec], writer)
        out = process_batch([rec], writer)
        assert out.stale == 1 and os_client.core(T, "c1")["name"] == "a"

    def test_item_versions_order_item_documents(self, world, os_client, writer):
        world.create("c1")
        first = world.add_item("c1", asset())
        later = world.reorder("c1", "ASSET#a1", "z")
        process_batch([record(world.core_row("c1")), later], writer)
        process_batch([first], writer)
        assert os_client.item(T, "c1", "ASSET#a1")["orderKey"] == "z"


class TestDelete:
    def test_remove_deletes_the_document(self, world, os_client, writer):
        world.create("c1")
        world.add_item("c1", asset())
        index_rows(world, writer, ("c1", None), ("c1", "ASSET#a1"))
        gone_item = world.remove_row("c1", "ASSET#a1")
        gone_core = world.remove_row("c1")
        out = process_batch([gone_item, gone_core], writer)
        assert out.failed == [] and out.deindexed == 2
        assert os_client.docs == {}

    def test_a_delete_of_an_unindexed_document_is_a_success(self, world, writer):
        world.create("c1")
        out = process_batch([world.remove_row("c1")], writer)
        assert out.failed == [] and out.deindexed == 0

    def test_the_delete_version_is_the_removed_rows_version_plus_one(
        self, world, os_client, writer
    ):
        world.create("c1")
        world.add_item("c1", asset())
        index_rows(world, writer, ("c1", None), ("c1", "ASSET#a1"))
        version = world.item_row("c1", "ASSET#a1")["item_version"]
        process_batch([world.remove_row("c1", "ASSET#a1")], writer)
        assert os_client.versions[(ITEMS, f"{T}#c1#ASSET#a1")] == version + 1

    def test_a_stale_upsert_cannot_resurrect_a_deleted_document(self, world, os_client, writer):
        upsert = world.create("c1")
        process_batch([upsert], writer)
        process_batch([world.remove_row("c1")], writer)
        out = process_batch([upsert], writer)
        assert out.failed == [] and out.stale == 1
        assert os_client.core(T, "c1") is None

    def test_a_delete_older_than_the_document_is_dropped(self, world, os_client, writer):
        world.create("c1")
        stale_remove = record(None, world.core_row("c1"))
        process_batch([world.rename("c1", "x"), world.rename("c1", "y")], writer)
        out = process_batch([stale_remove], writer)
        assert out.failed == [] and os_client.core(T, "c1") is not None

    def test_remove_without_an_old_image_is_reported(self, world, writer):
        rec = world.create("c1")
        rec["eventName"] = "REMOVE"
        del rec["dynamodb"]["NewImage"]
        assert process_batch([rec], writer).failed == [seq(rec)]


class TestPartialFailure:
    def test_only_the_failed_record_is_reported(self, world, os_client, writer):
        a, b, c = world.create("a"), world.create("b"), world.create("c")
        os_client.fail_ids[f"{T}#b"] = 429
        out = process_batch([a, b, c], writer)
        assert out.failed == [seq(b)]
        assert os_client.core(T, "a") and os_client.core(T, "c")
        assert os_client.core(T, "b") is None

    def test_the_failed_record_succeeds_on_retry(self, world, os_client, writer):
        b = world.create("b")
        os_client.fail_ids[f"{T}#b"] = 503
        assert process_batch([b], writer).failed == [seq(b)]
        os_client.fail_ids.clear()
        assert process_batch([b], writer).failed == []
        assert os_client.core(T, "b")

    def test_a_mapping_rejection_is_reported(self, world, os_client, writer):
        b = world.create("c1")
        os_client.fail_ids[f"{T}#c1"] = 400
        assert process_batch([b], writer).failed == [seq(b)]

    def test_a_bulk_that_raises_fails_every_record(self, world, os_client, writer):
        os_client.fail_bulk = True
        recs = [world.create("a"), world.create("b")]
        assert process_batch(recs, writer).failed == [seq(r) for r in recs]

    def test_an_empty_batch_writes_nothing(self, os_client, writer):
        assert process_batch([], writer).failed == []
        assert os_client.bulk_calls == 0
