"""The entity search projection across Trash, restore and purge.

Every event is reconciled against the authoritative ``CORE`` row, so the document an
entity has depends on what the entity IS, not on which event arrived last:

* live            → the full document;
* Trash           → a minimal document (name, status, ``deleted_at``, ``purge_at``);
* purging/absent  → no document, and a late event cannot bring one back.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tests._support.activity import make_test_ctx
from tests.entities.workers.conftest import T, claim_for_purge, make_entity


@pytest.fixture()
def indexer(moto_repo, monkeypatch):
    from workers.index_entities import logic

    gateway = MagicMock()
    monkeypatch.setattr(logic, "_repository", moto_repo)
    monkeypatch.setattr(logic, "search_gateway", gateway)
    logic.reset_caches()
    return logic, gateway, moto_repo


def _indexed(gateway) -> dict:
    gateway.index_entity.assert_called_once()
    return gateway.index_entity.call_args.args[0]


class TestLiveEntity:
    def test_the_full_document_carries_the_new_mapped_fields(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "e1", external_ids={"imdb": "nm1"})
        logic.process_event("ev", T, "EntityCreated", {"entity_id": "e1"})
        doc = _indexed(gateway)
        assert doc["status"] == "active"
        assert doc["created_by"] == "u-1"
        assert doc["aliases"] == ["Alias"]
        assert doc["deleted_at"] is None and doc["purge_at"] is None
        gateway.delete_entity.assert_not_called()


class TestTrash:
    def test_a_trashed_entity_keeps_a_minimal_document(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "e1", external_ids={"imdb": "nm1"})
        trashed = repo.soft_delete(T, "e1", ctx=make_test_ctx(), retention_days=3)
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "e1"})
        doc = _indexed(gateway)
        assert doc["status"] == "deleted"
        assert doc["name"] == "Name e1" and doc["entity_type_id"] == "person"
        assert doc["deleted_at"] == trashed["deleted_at"]
        assert doc["purge_at"] == trashed["purge_at"]
        assert doc["created_by"] == "u-1"
        # Minimal: nothing a browse needs and nothing worth leaking from Trash.
        assert doc["aliases"] == [] and doc["external_ids"] == {}
        assert doc["external_id_values"] == []
        assert doc["key_art_thumbnail"] is None and doc["primary_asset_id"] is None
        gateway.delete_entity.assert_not_called()

    @pytest.mark.parametrize("event", ["EntityDeleted", "EntityTrashed", "EntityUpdated"])
    def test_the_event_name_does_not_change_the_result(self, indexer, event):
        logic, gateway, repo = indexer
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        logic.process_event("ev", T, event, {"entity_id": "e1"})
        assert _indexed(gateway)["status"] == "deleted"

    def test_restore_rebuilds_the_full_document(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        repo.restore(T, "e1", ctx=make_test_ctx())
        logic.process_event("ev", T, "EntityRestored", {"entity_id": "e1"})
        doc = _indexed(gateway)
        assert doc["status"] == "active" and doc["aliases"] == ["Alias"]
        assert doc["purge_at"] is None and doc["deleted_at"] is None

    def test_a_delete_event_that_lost_the_race_to_a_restore_does_not_hide_the_entity(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        repo.restore(T, "e1", ctx=make_test_ctx())
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "e1"})
        assert _indexed(gateway)["status"] == "active"


class TestPurge:
    def test_a_purging_entity_has_no_document(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        claim_for_purge(repo, "e1")
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "e1"})
        gateway.index_entity.assert_not_called()
        gateway.delete_entity.assert_called_once_with(T, "e1")

    @pytest.mark.parametrize("event", ["EntityCreated", "EntityUpdated", "EntityRestored"])
    def test_a_late_event_cannot_recreate_the_document_of_a_purging_entity(self, indexer, event):
        logic, gateway, repo = indexer
        make_entity(repo, "e1")
        claim_for_purge(repo, "e1", from_trash=False)
        logic.process_event("ev", T, event, {"entity_id": "e1"})
        gateway.index_entity.assert_not_called()
        gateway.delete_entity.assert_called_once_with(T, "e1")

    def test_a_late_event_for_an_entity_whose_core_is_gone_deletes_instead_of_indexing(
        self, indexer
    ):
        logic, gateway, _repo = indexer
        logic.process_event("ev", T, "EntityUpdated", {"entity_id": "never-existed"})
        gateway.index_entity.assert_not_called()
        gateway.delete_entity.assert_called_once_with(T, "never-existed")

    def test_purged_deletes_the_document_without_reading_the_row(self, indexer, monkeypatch):
        logic, gateway, _repo = indexer
        monkeypatch.setattr(logic, "_repository", MagicMock(side_effect=AssertionError))
        logic.process_event("ev", T, "EntityPurged", {"entity_id": "e1"})
        gateway.delete_entity.assert_called_once_with(T, "e1")

    def test_a_missing_entity_id_is_rejected(self, indexer):
        logic, _gateway, _repo = indexer
        with pytest.raises(ValueError):
            logic.process_event("ev", T, "EntityPurged", {})


class TestMerge:
    def test_both_sides_are_reindexed_from_their_rows(self, indexer):
        logic, gateway, repo = indexer
        make_entity(repo, "a")
        make_entity(repo, "b")
        logic.process_event(
            "ev", T, "EntityMerged", {"canonical_entity_id": "a", "merged_entity_id": "b"}
        )
        assert [c.args[0]["entity_id"] for c in gateway.index_entity.call_args_list] == ["b", "a"]


class TestTheGateway:
    def test_the_trash_document_is_written_under_the_same_id_as_the_live_one(self, monkeypatch):
        from workers.index_entities import search_gateway as gw

        client = MagicMock()
        monkeypatch.setattr(gw, "_get_client", lambda: client)
        gw.index_entity(
            {"tenant_id": T, "entity_id": "e1", "status": "deleted", "name": "n"}, doc_seq=1
        )
        assert client.index.call_args.kwargs["id"] == f"{T}:e1"
        assert client.index.call_args.kwargs["body"]["status"] == "deleted"
