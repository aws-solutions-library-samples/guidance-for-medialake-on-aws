"""Entity-graph events keep BOTH media projections' entity links fresh.

An asset-sourced link names its asset. An entity<->entity edge, a merge or a delete names no
asset, yet changes the related ids on every asset document that reaches an endpoint. Both
indexers fan out through each entity's incoming link copies to the same set.
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

_CORE_ROWS = [
    {
        "entity_type": "asset_core",
        "asset_id": "a1",
        "tenant_id": "t1",
        "title": "Interview",
        "asset_type": "video",
        "status": "active",
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "META#CORE",
    },
]


@pytest.fixture
def entities_table(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="t-entities",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "t-entities")
        monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "t-entities")
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        yield table


@pytest.fixture(autouse=True)
def _fresh_batch():
    """Each test is one invocation: the indexer refreshes an asset once per batch."""
    from workers.index_segments import logic

    logic.begin_batch()
    yield
    logic.begin_batch()


def _edge(table, src, src_type, tgt, tgt_type, rid):
    common = {"source_id": src, "source_type": src_type, "target_id": tgt, "target_type": tgt_type}
    src_kind = "ASSET" if src_type == "asset" else "ENTITY"
    tgt_kind = "ASSET" if tgt_type == "asset" else "ENTITY"
    table.put_item(
        Item={
            "PK": f"TENANT#t1#{src_kind}#{src}",
            "SK": f"REL#{rid}",
            "direction": "outgoing",
            **common,
        }
    )
    table.put_item(
        Item={
            "PK": f"TENANT#t1#{tgt_kind}#{tgt}",
            "SK": f"REL#{rid}",
            "direction": "incoming",
            **common,
        }
    )


def _entity(table, eid, type_id, **extra):
    table.put_item(
        Item={"PK": f"TENANT#t1#ENTITY#{eid}", "SK": "CORE", "entity_type_id": type_id, **extra}
    )


def _graph(table):
    """a1 -> iv (interview) -> topic; a2 -> topic directly; a3 unrelated."""
    _entity(table, "iv", "interview")
    _entity(table, "topic", "topic")
    _entity(table, "other", "topic")
    _edge(table, "a1", "asset", "iv", "interview", "r1")
    _edge(table, "iv", "interview", "topic", "topic", "r2")
    _edge(table, "a2", "asset", "topic", "topic", "r3")
    _edge(table, "a3", "asset", "other", "topic", "r4")


class TestTheAssetIndexerFansOut:
    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_an_entity_to_entity_edge_reindexes_every_asset_that_reaches_an_endpoint(
        self, mock_repo, mock_gateway, entities_table
    ):
        from workers.index_assets import logic

        _graph(entities_table)
        mock_repo.get_asset_tree.return_value = _CORE_ROWS
        logic.process_event(
            "evt",
            "t1",
            "RelationshipCreated",
            {
                "source_id": "iv",
                "source_type": "interview",
                "target_id": "topic",
                "target_type": "topic",
                "relationship_type": "about-topic",
            },
        )
        reindexed = sorted(c.args[1] for c in mock_repo.get_asset_tree.call_args_list)
        # iv's assets (a1) and topic's assets (a2, and a1 again via iv) — never a3.
        assert reindexed == ["a1", "a2"]
        assert mock_gateway.index_asset.call_count == 2

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_a_merge_reindexes_the_assets_of_both_identities(
        self, mock_repo, mock_gateway, entities_table
    ):
        from workers.index_assets import logic

        _graph(entities_table)
        mock_repo.get_asset_tree.return_value = _CORE_ROWS
        logic.process_event(
            "evt",
            "t1",
            "EntityMerged",
            {"merged_entity_id": "other", "canonical_entity_id": "topic"},
        )
        assert sorted(c.args[1] for c in mock_repo.get_asset_tree.call_args_list) == [
            "a1",
            "a2",
            "a3",
        ]

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_a_delete_reindexes_the_entitys_assets(self, mock_repo, mock_gateway, entities_table):
        from workers.index_assets import logic

        _graph(entities_table)
        mock_repo.get_asset_tree.return_value = _CORE_ROWS
        logic.process_event("evt", "t1", "EntityDeleted", {"entity_id": "other"})
        assert [c.args[1] for c in mock_repo.get_asset_tree.call_args_list] == ["a3"]

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_a_rename_reindexes_the_entitys_assets(self, mock_repo, mock_gateway, entities_table):
        """Names ride the media documents: a rename is a link change."""
        from workers.index_assets import logic

        _graph(entities_table)
        mock_repo.get_asset_tree.return_value = _CORE_ROWS
        logic.process_event("evt", "t1", "EntityUpdated", {"entity_id": "other", "name": "New"})
        assert [c.args[1] for c in mock_repo.get_asset_tree.call_args_list] == ["a3"]

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_an_asset_sourced_unlink_still_reindexes_that_asset_only(
        self, mock_repo, mock_gateway, entities_table
    ):
        from workers.index_assets import logic

        _graph(entities_table)
        mock_repo.get_asset_tree.return_value = _CORE_ROWS
        logic.process_event(
            "evt",
            "t1",
            "RelationshipDeleted",
            {"source_id": "a1", "source_type": "asset", "target_id": "iv"},
        )
        mock_repo.get_asset_tree.assert_called_once_with("t1", "a1")

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_an_edge_nothing_links_to_is_a_no_op_not_an_error(
        self, mock_repo, mock_gateway, entities_table
    ):
        from workers.index_assets import logic

        logic.process_event(
            "evt",
            "t1",
            "RelationshipCreated",
            {"source_id": "x", "source_type": "person", "target_id": "y", "target_type": "org"},
        )
        mock_repo.get_asset_tree.assert_not_called()

    @patch("workers.index_assets.logic.search_gateway")
    @patch("workers.index_assets.logic._repository")
    def test_an_unrelated_event_without_an_asset_id_is_still_refused(self, mock_repo, mock_gateway):
        from workers.index_assets import logic

        with pytest.raises(ValueError, match="Missing asset_id"):
            logic.process_event("evt", "t1", "AssetCreated", {})


class TestTheSegmentIndexerRefreshesInPlace:
    @patch("workers.index_segments.logic.search_gateway")
    def test_an_entity_to_entity_edge_rewrites_the_same_assets_segments(
        self, mock_gateway, entities_table
    ):
        from workers.index_segments import logic

        _graph(entities_table)
        mock_gateway.update_asset_segments.return_value = 4
        touched = logic.process_entity_link_event(
            "t1",
            "RelationshipCreated",
            {
                "source_id": "iv",
                "source_type": "interview",
                "target_id": "topic",
                "target_type": "topic",
            },
        )
        calls = mock_gateway.update_asset_segments.call_args_list
        assert sorted(c.args[1] for c in calls) == ["a1", "a2"]
        assert touched == 8
        # The fields written are the resolver's four, with the hop applied.
        fields_a1 = next(c.args[2] for c in calls if c.args[1] == "a1")
        assert fields_a1["entity_ids"] == ["iv", "topic"]
        assert fields_a1["entity_ids_direct"] == ["iv"]

    @patch("workers.index_segments.logic.search_gateway")
    def test_an_asset_sourced_link_refreshes_that_asset(self, mock_gateway, entities_table):
        from workers.index_segments import logic

        _graph(entities_table)
        mock_gateway.update_asset_segments.return_value = 1
        logic.process_entity_link_event(
            "t1", "AssetRelationshipCreated", {"asset_id": "a1", "target_id": "iv"}
        )
        mock_gateway.update_asset_segments.assert_called_once()
        assert mock_gateway.update_asset_segments.call_args.args[:2] == ("t1", "a1")

    @patch("workers.index_segments.logic.search_gateway")
    def test_a_rename_rewrites_the_entitys_segments(self, mock_gateway, entities_table):
        from workers.index_segments import logic

        _graph(entities_table)
        mock_gateway.update_asset_segments.return_value = 2
        logic.process_entity_link_event("t1", "EntityUpdated", {"entity_id": "other"})
        assert [c.args[1] for c in mock_gateway.update_asset_segments.call_args_list] == ["a3"]

    def test_a_reindex_request_rebuilds_that_assets_segments(self, monkeypatch):
        """The refill path after a SEGMENT_REVISION bump: a full rebuild, not a patch."""
        from workers.index_segments import logic

        seen = []
        monkeypatch.setattr(logic, "reindex_asset", lambda t, a: seen.append((t, a)) or 7)
        assert (
            logic.process_entity_link_event(
                "t1", logic.SEGMENTS_REINDEX_REQUESTED, {"asset_id": "a9"}
            )
            == 7
        )
        assert seen == [("t1", "a9")]

    def test_the_sqs_entry_point_requires_a_tenant(self):
        from workers.index_segments import handler

        class Rec:
            body = '{"id": "e", "detail-type": "EntityDeleted", "detail": {"entity_id": "x"}}'

        with pytest.raises(ValueError, match="Missing tenant"):
            handler.entity_link_record_handler(Rec())


class TestMergedEntitiesStayFindableByBothIdentities:
    def test_the_survivor_rides_as_related_via_the_merged_entity(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "dellery-dup", "person", merged_into="dellery")
        _entity(entities_table, "dellery", "person")
        _edge(entities_table, "a1", "asset", "dellery-dup", "person", "r1")

        links = entity_links_for_asset("t1", "a1")
        assert links.direct == (("dellery-dup", "person"),)
        assert links.related == (("dellery", "person", "dellery-dup"),)
        assert links.document_fields()["entity_ids"] == ["dellery", "dellery-dup"]

    def test_a_survivor_already_linked_directly_is_not_duplicated(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "dup", "person", merged_into="dellery")
        _entity(entities_table, "dellery", "person")
        _edge(entities_table, "a1", "asset", "dup", "person", "r1")
        _edge(entities_table, "a1", "asset", "dellery", "person", "r2")

        links = entity_links_for_asset("t1", "a1")
        assert links.related == ()
        assert links.document_fields()["entity_ids"] == ["dellery", "dup"]


class TestSoftDeletedEntitiesStopNarrowingMedia:
    def test_a_soft_deleted_direct_entity_is_dropped(self, entities_table):
        from infra.entity_links import EMPTY_LINKS, entity_links_for_asset

        _entity(entities_table, "gone", "person", status="deleted")
        _edge(entities_table, "a1", "asset", "gone", "person", "r1")
        assert entity_links_for_asset("t1", "a1") == EMPTY_LINKS

    def test_a_soft_deleted_intermediate_takes_its_related_entities_with_it(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, "iv", "interview", status="deleted")
        _entity(entities_table, "topic", "topic")
        _entity(entities_table, "dellery", "person")
        _edge(entities_table, "a1", "asset", "iv", "interview", "r1")
        _edge(entities_table, "iv", "interview", "topic", "topic", "r2")
        _edge(entities_table, "a1", "asset", "dellery", "person", "r3")

        fields = entity_links_for_asset("t1", "a1").document_fields()
        assert fields["entity_ids"] == ["dellery"]

    def test_a_missing_row_is_still_kept_by_id(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _edge(entities_table, "a1", "asset", "no-row", "person", "r1")
        assert entity_links_for_asset("t1", "a1").direct == (("no-row", ""),)
