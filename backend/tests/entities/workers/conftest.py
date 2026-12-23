"""Fixtures shared by the lifecycle projection tests: real entity tables on moto."""

from __future__ import annotations

import pytest
from moto import mock_aws

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import create_entity_tables

T = "tnt_0123456789abcdef"


@pytest.fixture()
def moto_repo(monkeypatch):
    """An ``EntityRepository`` over freshly created data and control tables."""
    import api.handler  # noqa: F401  (sets up the import paths)
    from infra import entity_writes, identity_repository, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(identity_repository, "_resource", None)
        monkeypatch.setattr(identity_repository, "_dynamodb_client", None)
        tables = create_entity_tables(monkeypatch)
        repo = repositories.EntityRepository()
        repo.tables = tables
        yield repo


def make_entity(repo, entity_id: str, **extra) -> None:
    repo.create(
        {
            "tenant_id": T,
            "entity_id": entity_id,
            "name": extra.pop("name", f"Name {entity_id}"),
            "entity_type_id": extra.pop("entity_type_id", "person"),
            "aliases": extra.pop("aliases", ["Alias"]),
            **extra,
        },
        ctx=make_test_ctx(),
    )


def claim_for_purge(repo, entity_id: str, *, from_trash: bool = True) -> None:
    from infra.identity_repository import IdentityRepository

    job = IdentityRepository().purge_job_item(
        T, entity_id, reason="permanent_delete", requested_by={"type": "user", "id": "u-1"}
    )
    assert repo.claim_purge(T, entity_id, ctx=make_test_ctx(), job=job, from_trash=from_trash)
