"""Contract: the graph sync worker consumes EntityMerged and the removal trigger."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from tests._support import lifecycle_contract as contract


@pytest.fixture()
def graph():
    from workers.graph_sync import handler as h

    with (
        patch.object(h, "_run_query", return_value={"results": []}) as run,
        patch.object(h, "_distinct_edge_labels", return_value=[]),
    ):
        yield h, run


def test_merged_deletes_the_losers_vertex(graph):
    h, run = graph
    event = contract.envelope("entity-merged")
    h._process_record({"body": json.dumps(event)})
    detail = event["detail"]
    queries = [c.args[0] for c in run.call_args_list]
    assert any("DETACH DELETE" in q and detail["merged_entity_id"] in q for q in queries)
    assert not any(detail["canonical_entity_id"] in q and "DETACH DELETE" in q for q in queries)


def test_the_merged_fixture_is_a_routable_event_type():
    from workers.graph_sync.handler import EVENT_HANDLER_MAP

    assert contract.LIFECYCLE["entity-merged"] in EVENT_HANDLER_MAP


def test_entity_deleted_remains_the_vertex_removal_trigger(graph):
    """Owner decision: the removal event is EntityDeleted, not the new family."""
    from workers.graph_sync.handler import EVENT_HANDLER_MAP

    h, run = graph
    assert EVENT_HANDLER_MAP["EntityDeleted"] == "_handle_entity_deleted"
    h._process_record(
        {
            "body": json.dumps(
                {
                    "id": "e",
                    "detail-type": "EntityDeleted",
                    "detail": {"tenant_id": "default", "entity_id": "entity-1"},
                }
            )
        }
    )
    assert "DETACH DELETE" in run.call_args.args[0]


def test_a_merged_event_without_its_ids_is_refused(graph):
    h, _run = graph
    broken = {**contract.invalid("entity-merged"), "id": "e"}
    with pytest.raises((ValueError, KeyError)):
        h._process_record({"body": json.dumps(broken)})
