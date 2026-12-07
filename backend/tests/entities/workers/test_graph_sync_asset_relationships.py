"""Cross-asset relationships must reach the graph.

The bug: the assets service publishes ``AssetRelationshipAdded`` when an
asset-to-asset relationship is created, and **nothing subscribed to it**. So the
Related tab's list — which reads the DynamoDB ``REL#`` rows directly — showed the
relationship while ``GET /entities/assets/{id}/graph`` returned the centre node and
zero edges, and the graph modal fell into its "nothing to show" state.

Two near-identical detail-type names are how it survived:

* ``AssetRelationshipCreated`` — asset → **entity**, from the entities service. Routed.
* ``AssetRelationshipAdded``   — asset → **asset**, from the assets service. Was not.

Verified live before the fix: for a pair with a ``DERIVED_FROM`` relationship, the
assets endpoint returned it and the graph endpoint returned ``nodes: 1, edges: 0``.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from entities.workers.graph_sync import handler as graph_handler
from entities.workers.graph_sync.mapper import EVENT_TYPE_TO_HANDLER, GRAPH_SYNC_EVENT_TYPES

ADDED = {
    "tenant_id": "t-1",
    "source_asset_id": "01a0644c9724_82c813504d4c",
    "target_asset_id": "01a060b3225f_c474cec12e57",
    "type": "DERIVED_FROM",
    "relationship_id": "rel_3dba79f3cb1b4cfe",
}


class TestTheEventsAreRouted:
    """The wiring half of the bug — nothing was listening."""

    @pytest.mark.parametrize("detail_type", ["AssetRelationshipAdded", "AssetRelationshipRemoved"])
    def test_the_worker_accepts_the_event(self, detail_type):
        assert detail_type in GRAPH_SYNC_EVENT_TYPES

    @pytest.mark.parametrize("detail_type", ["AssetRelationshipAdded", "AssetRelationshipRemoved"])
    def test_the_event_has_a_handler(self, detail_type):
        assert detail_type in EVENT_TYPE_TO_HANDLER
        assert hasattr(graph_handler, EVENT_TYPE_TO_HANDLER[detail_type])

    def test_it_is_not_confused_with_the_asset_to_entity_handler(self):
        # The names differ by one word and the edges join different vertex classes.
        assert (
            EVENT_TYPE_TO_HANDLER["AssetRelationshipAdded"]
            != EVENT_TYPE_TO_HANDLER["AssetRelationshipCreated"]
        )


class TestTheEdgeIsProjected:
    def test_it_merges_between_the_two_assets(self):
        with patch.object(graph_handler, "_run_edge_merge") as merge:
            graph_handler._handle_asset_to_asset_relationship_added(dict(ADDED))
        query = merge.call_args.args[0]
        assert ADDED["source_asset_id"] in query
        assert ADDED["target_asset_id"] in query

    def test_the_edge_label_is_the_relationship_type(self):
        with patch.object(graph_handler, "_run_edge_merge") as merge:
            graph_handler._handle_asset_to_asset_relationship_added(dict(ADDED))
        assert "DERIVED_FROM" in merge.call_args.args[0]

    def test_the_edge_is_keyed_on_the_minted_id(self):
        # Not on (source, target, type): DERIVED_FROM is multi_instance, so several
        # edges legitimately run between one pair — four crops of one photo are four
        # revocable relationships — and keying on the triple would collapse them.
        with patch.object(graph_handler, "_run_edge_merge") as merge:
            graph_handler._handle_asset_to_asset_relationship_added(dict(ADDED))
        assert ADDED["relationship_id"] in merge.call_args.args[0]

    def test_two_edges_between_one_pair_stay_distinct(self):
        queries = []
        with patch.object(
            graph_handler, "_run_edge_merge", side_effect=lambda q, *a, **k: queries.append(q)
        ):
            graph_handler._handle_asset_to_asset_relationship_added(dict(ADDED))
            graph_handler._handle_asset_to_asset_relationship_added(
                {**ADDED, "relationship_id": "rel_second"}
            )
        assert queries[0] != queries[1]

    @pytest.mark.parametrize(
        "edge_type",
        [
            "DERIVED_FROM",
            "DUPLICATE_OF",
            "MEMBER_OF",
            "REFERENCES",
            "DEPENDS_ON",
            "GROUPED_WITH",
            "ATTACHES_TO",
        ],
    )
    def test_every_relationship_type_is_a_permitted_edge_label(self, edge_type):
        # merge_edge validates the label, so a type missing from the allow-list would
        # raise rather than project. Only DERIVED_FROM was listed before this change.
        with patch.object(graph_handler, "_run_edge_merge"):
            graph_handler._handle_asset_to_asset_relationship_added({**ADDED, "type": edge_type})

    def test_a_missing_type_falls_back_rather_than_raising(self):
        # An event without a type is malformed, but dropping the edge entirely is
        # worse than recording an untyped relation the UI can still draw.
        with patch.object(graph_handler, "_run_edge_merge") as merge:
            graph_handler._handle_asset_to_asset_relationship_added({**ADDED, "type": ""})
        assert "RELATED_TO" in merge.call_args.args[0]


class TestTheEdgeIsRemoved:
    def test_it_deletes_by_the_minted_id(self):
        # The assets route resolves exactly one id and refuses an ambiguous delete, so
        # this removes precisely the edge that went away rather than every edge of
        # that type between the pair.
        with patch.object(graph_handler, "_run_query") as run:
            graph_handler._handle_asset_to_asset_relationship_removed(
                {"tenant_id": "t-1", "relationship_id": "rel_3dba79f3cb1b4cfe"}
            )
        assert "rel_3dba79f3cb1b4cfe" in run.call_args.args[0]
