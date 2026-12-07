"""The entity indexer projects ``analysisStatus`` into ``analysis_status``.

Entity metadata is not indexed wholesale, so the live or final status of an interview
built from a live source has to be its own keyword for the search facet and the badge.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")


@pytest.fixture
def logic_mod():
    from workers.index_entities import logic

    logic.reset_caches()
    yield logic
    logic.reset_caches()


def _interview(metadata) -> dict:
    return {
        "entity_id": "e-1",
        "tenant_id": "t-1",
        "entity_type_id": "interview",
        "name": "Interview",
        "metadata": metadata,
    }


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"analysisStatus": "live"}, "live"),
        ({"analysisStatus": "final", "closedReason": "stalled"}, "final"),
        # The governed metadata route stores schema-keyed sub-documents.
        ({"sch-interview": {"analysisStatus": "final"}}, "final"),
        # Minted flat as live, then closed through the governed route: the later write
        # wins (an on_open interview stayed live on a test deployment when flat was read first).
        (
            {"analysisStatus": "live", "entity.interview": {"analysisStatus": "final"}},
            "final",
        ),
        # Not a closed value, not projected.
        ({"analysisStatus": "pending"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_the_status_is_projected_only_when_it_is_live_or_final(logic_mod, metadata, expected):
    # The type catalog (read for the metadata field rows) has no interview row here.
    with (
        patch.object(logic_mod, "_key_art_thumbnail", return_value=None),
        patch.object(logic_mod, "_repository") as repo,
    ):
        repo.list_entity_types.return_value = []
        doc = logic_mod._build_doc(_interview(metadata))
    assert doc["analysis_status"] == expected


@pytest.mark.parametrize("detail_type", ["EntityMetadataUpdated", "MetadataAliasUpdated"])
def test_a_governed_metadata_write_reindexes_the_entity(logic_mod, detail_type):
    # Closing a live interview is a governed metadata write with no EntityUpdated; on
    # a test deployment the closed interviews kept matching search's live filter until this.
    detail = {"tenant_id": "t-1", "scope": "entity", "resource_id": "e-1", "namespace": "n"}
    with patch.object(logic_mod, "_reindex") as reindex:
        logic_mod.process_event("ev-1", "t-1", detail_type, detail)
    assert [c.args for c in reindex.call_args_list] == [("t-1", "e-1")]


def test_a_metadata_event_of_another_scope_is_ignored(logic_mod):
    detail = {"tenant_id": "t-1", "scope": "asset", "resource_id": "a-1"}
    with patch.object(logic_mod, "_reindex") as reindex:
        logic_mod.process_event("ev-1", "t-1", "EntityMetadataUpdated", detail)
    reindex.assert_not_called()
