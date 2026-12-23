"""The purge's link cleanup commits RelationshipDeleted, as the API unlink does.

Found on a test deployment: purging an entity removed both copies of each link from DynamoDB
but published nothing, so the relationship index kept the links and the daily
count-drift check reported the surviving endpoints as drifted.
"""

from __future__ import annotations

import json

import pytest

from shared_utilities import entity_keys as ek
from tests._support.activity import make_test_ctx
from tests._support.entity_tables import partition
from tests.entities.workers.conftest import T, claim_for_purge, make_entity


@pytest.fixture()
def purge(moto_repo, monkeypatch):
    from infra.identity_repository import IdentityRepository
    from workers.erasure import handler

    monkeypatch.setattr(handler, "publish_event", lambda _event: None)
    monkeypatch.setattr(handler, "_entities", moto_repo)
    monkeypatch.setattr(handler, "_identity", IdentityRepository())
    for name in dir(handler.clients):
        if name.startswith(("delete_", "redact_")) and callable(getattr(handler.clients, name)):
            monkeypatch.setattr(handler.clients, name, lambda *a, **k: 0)
    monkeypatch.setattr(handler.clients, "projections_pending", lambda *_a: [])
    return handler


def _link(repo, rid, source, target, source_type="person"):
    repo.create_relationship(
        T,
        relationship_id=rid,
        relationship_type="basedIn",
        source_id=source,
        source_type=source_type,
        target_id=target,
        target_type="person",
        metadata={},
        ctx=make_test_ctx(),
    )


def _committed_events(repo, entity_id):
    events = []
    for row in partition(repo.tables.data, ek.entity_pk(T, entity_id)):
        if str(row["SK"]).startswith("ACT#"):
            for event in row.get("events") or []:
                events.append((event["detail_type"], json.loads(event["detail"])))
    return events


def test_each_purged_link_commits_relationship_deleted(moto_repo, purge):
    for e in ("doomed", "keeper", "other"):
        make_entity(moto_repo, e)
    _link(moto_repo, "rel-out", "doomed", "keeper")
    _link(moto_repo, "rel-in", "other", "doomed")
    claim_for_purge(moto_repo, "doomed", from_trash=False)

    record = purge.purge_identity(T, "doomed")

    assert record["status"] == "completed"
    assert record["step_counts"]["relationships_deleted"] == 2
    deleted = [
        d
        for kind, d in _committed_events(moto_repo, "keeper")
        + _committed_events(moto_repo, "other")
        if kind == "RelationshipDeleted"
    ]
    assert {d["relationship_id"] for d in deleted} == {"rel-out", "rel-in"}
    out = next(d for d in deleted if d["relationship_id"] == "rel-out")
    assert (out["source_id"], out["target_id"], out["relationship_type"]) == (
        "doomed",
        "keeper",
        "basedIn",
    )
    assert out["performed_by"] == "purge-worker"


def test_an_asset_link_publishes_directly(moto_repo, purge, monkeypatch):
    published = []
    monkeypatch.setattr(purge, "publish_event", published.append)
    make_entity(moto_repo, "doomed")
    moto_repo.create_relationship(
        T,
        relationship_id="rel-asset",
        relationship_type="mentions",
        source_id="asset-1",
        source_type="asset",
        target_id="doomed",
        target_type="person",
        metadata={},
        ctx=make_test_ctx(),
    )
    claim_for_purge(moto_repo, "doomed", from_trash=False)
    purge.purge_identity(T, "doomed")
    deleted = [e for e in published if getattr(e, "detail_type", "") == "RelationshipDeleted"]
    assert [(e.relationship_id, e.source_id, e.target_id) for e in deleted] == [
        ("rel-asset", "asset-1", "doomed")
    ]


def test_an_entity_link_is_not_published_twice(moto_repo, purge, monkeypatch):
    published = []
    monkeypatch.setattr(purge, "publish_event", published.append)
    for e in ("doomed", "keeper"):
        make_entity(moto_repo, e)
    _link(moto_repo, "rel-out", "doomed", "keeper")
    claim_for_purge(moto_repo, "doomed", from_trash=False)
    purge.purge_identity(T, "doomed")
    assert not [e for e in published if getattr(e, "detail_type", "") == "RelationshipDeleted"]


def test_no_links_commits_no_relationship_event(moto_repo, purge):
    make_entity(moto_repo, "alone")
    claim_for_purge(moto_repo, "alone", from_trash=False)
    record = purge.purge_identity(T, "alone")
    assert record["step_counts"]["relationships_deleted"] == 0


def test_the_survivor_keeps_no_link_rows(moto_repo, purge):
    for e in ("doomed", "keeper"):
        make_entity(moto_repo, e)
    _link(moto_repo, "rel-out", "doomed", "keeper")
    claim_for_purge(moto_repo, "doomed", from_trash=False)
    purge.purge_identity(T, "doomed")
    keeper_rows = partition(moto_repo.tables.data, ek.entity_pk(T, "keeper"))
    assert not [r for r in keeper_rows if str(r["SK"]).startswith("REL#")]
