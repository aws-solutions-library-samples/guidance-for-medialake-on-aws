"""Contract: the asset and segment indexers consume the lifecycle events.

Both name the entities whose linked assets an event makes stale; the asset and segment
projections must refresh the same set.
"""

from __future__ import annotations

import pytest

from tests._support import lifecycle_contract as contract

LIFECYCLE_FOR_LINKS = ["entity-trashed", "entity-restored", "entity-purging", "entity-merged"]


def _resolvers():
    from workers.index_assets import logic as assets
    from workers.index_segments import logic as segments

    return {"index_assets": assets, "index_segments": segments}


@pytest.mark.parametrize("indexer", ["index_assets", "index_segments"])
@pytest.mark.parametrize("name", ["entity-trashed", "entity-restored", "entity-purging"])
def test_a_single_entity_event_names_that_entity(indexer, name):
    event = contract.envelope(name)
    logic = _resolvers()[indexer]
    assert logic._entity_endpoints(event["detail-type"], event["detail"]) == [
        event["detail"]["entity_id"]
    ]


@pytest.mark.parametrize("indexer", ["index_assets", "index_segments"])
def test_merged_names_both_sides(indexer):
    event = contract.envelope("entity-merged")
    logic = _resolvers()[indexer]
    assert logic._entity_endpoints(event["detail-type"], event["detail"]) == [
        event["detail"]["merged_entity_id"],
        event["detail"]["canonical_entity_id"],
    ]


@pytest.mark.parametrize("indexer", ["index_assets", "index_segments"])
@pytest.mark.parametrize("name", LIFECYCLE_FOR_LINKS)
def test_each_event_is_one_the_indexer_reindexes_on(indexer, name):
    logic = _resolvers()[indexer]
    assert contract.LIFECYCLE[name] in logic._ENTITY_GRAPH_EVENTS


def test_entity_deleted_remains_a_reindex_trigger():
    for logic in _resolvers().values():
        assert "EntityDeleted" in logic._ENTITY_GRAPH_EVENTS


def test_both_indexers_reindex_on_every_lifecycle_event_that_leaves_a_link_behind():
    """``EntityPurged`` is excluded: by then the link rows it would fan out through are gone."""
    lifecycle = set(contract.LIFECYCLE.values()) - {"EntityPurged"}
    for logic in _resolvers().values():
        assert lifecycle <= logic._ENTITY_GRAPH_EVENTS
