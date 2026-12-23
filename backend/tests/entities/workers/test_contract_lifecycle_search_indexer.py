"""Contract: the entity search indexer consumes the lifecycle events."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tests._support import lifecycle_contract as contract
from tests._support.activity import make_test_ctx

ENTITY = "entity-02cff130-5427-4e5b-97e3-271937c68496"


@pytest.fixture()
def indexer(moto_repo, monkeypatch):
    from workers.index_entities import logic

    gateway = MagicMock()
    monkeypatch.setattr(logic, "_repository", moto_repo)
    monkeypatch.setattr(logic, "search_gateway", gateway)
    logic.reset_caches()
    return logic, gateway, moto_repo


def _seed(repo, tenant: str, entity_id: str = ENTITY) -> None:
    repo.create(
        {
            "tenant_id": tenant,
            "entity_id": entity_id,
            "name": "Maria Ruiz",
            "entity_type_id": "person",
        },
        ctx=make_test_ctx(),
    )


def _process(logic, name: str) -> tuple[str, str]:
    event = contract.envelope(name)
    logic.process_event(
        event["id"], event["detail"]["tenant_id"], event["detail-type"], event["detail"]
    )
    return event["detail"]["tenant_id"], event["detail"].get("entity_id", "")


def test_trashed_leaves_the_minimal_document(indexer):
    logic, gateway, repo = indexer
    tenant = contract.valid("entity-trashed")["detail"]["tenant_id"]
    _seed(repo, tenant)
    repo.soft_delete(tenant, ENTITY, ctx=make_test_ctx())
    _process(logic, "entity-trashed")
    doc = gateway.index_entity.call_args.args[0]
    assert doc["status"] == "deleted" and doc["purge_at"] and doc["deleted_at"]


def test_restored_rebuilds_the_full_document(indexer):
    logic, gateway, repo = indexer
    tenant = contract.valid("entity-restored")["detail"]["tenant_id"]
    _seed(repo, tenant)
    repo.soft_delete(tenant, ENTITY, ctx=make_test_ctx())
    repo.restore(tenant, ENTITY, ctx=make_test_ctx())
    _process(logic, "entity-restored")
    assert gateway.index_entity.call_args.args[0]["status"] == "active"


def test_purging_removes_the_document_and_a_late_event_cannot_bring_it_back(indexer):
    logic, gateway, repo = indexer
    tenant = contract.valid("entity-purging")["detail"]["tenant_id"]
    _seed(repo, tenant)
    repo.soft_delete(tenant, ENTITY, ctx=make_test_ctx())
    # claim_for_purge works in the conftest tenant; claim in this fixture's tenant instead.
    from infra.identity_repository import IdentityRepository

    job = IdentityRepository().purge_job_item(
        tenant, ENTITY, reason="trash_expired", requested_by={"type": "system"}
    )
    assert repo.claim_purge(tenant, ENTITY, ctx=make_test_ctx(), job=job, from_trash=True)
    _process(logic, "entity-purging")
    gateway.delete_entity.assert_called_with(tenant, ENTITY)
    gateway.index_entity.assert_not_called()


def test_purged_deletes_the_document(indexer):
    logic, gateway, _repo = indexer
    tenant, entity = _process(logic, "entity-purged")
    gateway.delete_entity.assert_called_once_with(tenant, entity)


def test_merged_reindexes_both_sides(indexer):
    logic, gateway, repo = indexer
    detail = contract.valid("entity-merged")["detail"]
    for side in ("canonical_entity_id", "merged_entity_id"):
        _seed(repo, detail["tenant_id"], detail[side])
    _process(logic, "entity-merged")
    assert [c.args[0]["entity_id"] for c in gateway.index_entity.call_args_list] == [
        detail["merged_entity_id"],
        detail["canonical_entity_id"],
    ]


@pytest.mark.parametrize("name", sorted(contract.LIFECYCLE))
def test_every_fixture_conforms_and_its_invalid_sibling_does_not(name):
    contract.conforming(name)


def test_unknown_fields_are_ignored(indexer):
    logic, gateway, _repo = indexer
    event = contract.envelope("entity-purged")
    assert any(k.startswith("x_") for k in event["detail"])
    logic.process_event("e", event["detail"]["tenant_id"], event["detail-type"], event["detail"])
    gateway.delete_entity.assert_called_once()


def test_an_event_without_the_entity_id_is_refused(indexer):
    logic, _gateway, _repo = indexer
    broken = contract.invalid("entity-purged")["detail"]
    with pytest.raises(ValueError):
        logic.process_event("e", broken["tenant_id"], "EntityPurged", broken)


def test_a_metadata_write_reindexes_the_entity_it_names(indexer):
    """`EntityMetadataUpdated` names the entity as `resource_id`; the document follows."""
    logic, gateway, repo = indexer
    detail = contract.valid("entity-metadata-updated")["detail"]
    _seed(repo, detail["tenant_id"], detail["resource_id"])
    logic.process_event("evt", detail["tenant_id"], "EntityMetadataUpdated", detail)
    assert gateway.index_entity.call_args.args[0]["entity_id"] == detail["resource_id"]


def test_an_asset_scope_alias_move_is_ignored(indexer):
    logic, gateway, _repo = indexer
    detail = contract.valid("metadata-alias-updated")["detail"]
    assert detail["scope"] == "asset"
    logic.process_event("evt", detail["tenant_id"], "MetadataAliasUpdated", detail)
    gateway.index_entity.assert_not_called()
    gateway.delete_entity.assert_not_called()
