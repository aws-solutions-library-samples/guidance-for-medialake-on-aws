"""``RelationshipUpdated`` reaches the graph, the entity index and the read plane.

An open-identity link is rewritten in place when a
live interview's end becomes known. The id does not change, so each projection
refreshes the same edge or document rather than adding one.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from entities.workers.graph_sync import handler as graph_handler
from entities.workers.graph_sync.mapper import EVENT_TYPE_TO_HANDLER, GRAPH_SYNC_EVENT_TYPES

_DETAIL = {
    "tenant_id": "t-1",
    "relationship_id": "rel-open",
    "relationship_type": "has-participant",
    "source_id": "entity-interview-1",
    "source_type": "interview",
    "target_id": "entity-person-1",
    "target_type": "person",
    "confidence": None,
    "start_time": "980.0",
    "end_time": "1250.5",
    "live": False,
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")


class TestGraphSync:
    def test_the_worker_routes_the_event(self):
        assert "RelationshipUpdated" in GRAPH_SYNC_EVENT_TYPES
        assert "RelationshipUpdated" in graph_handler.GRAPH_SYNC_EVENT_TYPES
        assert (
            graph_handler.EVENT_HANDLER_MAP["RelationshipUpdated"]
            == (EVENT_TYPE_TO_HANDLER["RelationshipUpdated"])
        )

    def test_an_entity_sourced_link_re_merges_the_same_edge_by_id(self):
        with patch.object(graph_handler, "_handle_relationship_created") as created:
            graph_handler._handle_relationship_updated(dict(_DETAIL))
        shaped = created.call_args.args[0]
        assert shaped["relationship_id"] == "rel-open"
        # A null confidence is "not stated", never written to the edge as null.
        assert "confidence" not in shaped

    def test_an_asset_sourced_link_merges_through_the_asset_handler(self):
        detail = {**_DETAIL, "source_id": "hour-asset-1", "source_type": "asset"}
        with patch.object(graph_handler, "_handle_asset_relationship_created") as created:
            graph_handler._handle_relationship_updated(detail)
        shaped = created.call_args.args[0]
        assert (shaped["asset_id"], shaped["entity_id"]) == ("hour-asset-1", "entity-person-1")


class TestIndexEntities:
    def test_both_entity_endpoints_are_reindexed(self):
        from workers.index_entities import logic

        with patch.object(logic, "_reindex") as reindex:
            logic.process_event("ev-1", "t-1", "RelationshipUpdated", dict(_DETAIL))
        assert sorted(c.args[1] for c in reindex.call_args_list) == [
            "entity-interview-1",
            "entity-person-1",
        ]

    def test_an_asset_source_has_no_entity_document(self):
        from workers.index_entities import logic

        detail = {**_DETAIL, "source_id": "hour-asset-1", "source_type": "asset"}
        with patch.object(logic, "_reindex") as reindex:
            logic.process_event("ev-1", "t-1", "RelationshipUpdated", detail)
        assert [c.args[1] for c in reindex.call_args_list] == ["entity-person-1"]


class TestReadPlane:
    def test_the_link_document_is_re_projected_from_the_row(self):
        from workers.project_read_plane import logic

        with patch.object(logic, "_project_link") as project:
            logic.process_event("ev-1", "t-1", "RelationshipUpdated", dict(_DETAIL))
        assert project.call_args.args[:3] == ("t-1", "entity-interview-1", "rel-open")
