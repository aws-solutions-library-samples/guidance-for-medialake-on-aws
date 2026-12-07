"""Key art is ONE transaction: art row, register row, metadata pointer, Activity.

A write that fails validation or loses the alias race leaves no active art row.
"""

from __future__ import annotations

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as keys
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"
NS = "sch-person"


def _ctx():
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}})


@pytest.fixture()
def tables(monkeypatch):
    from infra import display_art_repository, entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(display_art_repository, "_resource", None)
        yield create_entity_tables(monkeypatch)


@pytest.fixture()
def repo(tables):
    from infra.repositories import EntityRepository

    r = EntityRepository()
    r.create(
        {"tenant_id": T, "entity_id": "e1", "entity_type_id": "person", "name": "Ada"},
        ctx=_ctx(),
        if_absent=True,
    )
    return r


@pytest.fixture()
def art():
    from infra.display_art_repository import DisplayArtRepository

    return DisplayArtRepository()


@pytest.fixture()
def transactions(monkeypatch):
    """Count the ``transact_write_items`` calls the entity write path makes."""
    from infra import entity_writes

    real = entity_writes._client()
    calls = []

    class Spy:
        def transact_write_items(self, **kw):
            calls.append(kw["TransactItems"])
            return real.transact_write_items(**kw)

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(entity_writes, "_client", lambda: Spy())
    return calls


def _fields(slot="poster"):
    return {
        "object_key": "k/abc.png",
        "media_path": "/media/display/k/abc.png",
        "content_type": "image/png",
        "content_hash": "h" * 64,
        "size_bytes": 10,
        "width": 800,
        "height": 1200,
        "origin": "human",
        "created_by": "u1",
    }


def _metadata_write(expected_latest=None, version=1):
    from domain.metadata_write import MetadataWrite

    path = "/media/display/k/abc.png"
    return MetadataWrite(
        namespace=NS,
        alias={
            "production": version,
            "latest": version,
            "production_value": {"keyArt": path},
            "updated_at": "t",
        },
        expected_latest=expected_latest,
        version=version,
        record={"value": {"keyArt": path}, "created_by": "u1", "created_at": "t"},
    )


def _sks(tables, entity_id="e1", table=None):
    table = table or tables.data
    pk = keys.entity_pk(T, entity_id)
    return {r["SK"] for r in partition(table, pk)}


def _art_rows(tables):
    return {sk for sk in _sks(tables) if sk.startswith("ART#")}


def _register(tables):
    return [
        r for r in partition(tables.control, keys.tenant_pk(T)) if r["SK"].startswith("ARTREG#")
    ]


def _set_art(repo, art, ctx, *, write):
    return repo.write_metadata(
        T,
        "e1",
        [write],
        ctx=ctx.child(2),
        extend=lambda w: art.stage_put(w, T, "e1", "poster", ctx=ctx.child(1), **_fields()),
    )


class TestArtAndMetadataCommitTogether:
    def test_one_transaction_writes_every_row(self, repo, art, tables, transactions):
        ctx = _ctx()
        before = len(transactions)
        _set_art(repo, art, ctx, write=_metadata_write())
        assert len(transactions) - before == 1
        assert _art_rows(tables) == {"ART#poster"}
        assert len(_register(tables)) == 1
        sks = _sks(tables)
        assert any(sk.startswith("META#V#") for sk in sks) and any(
            sk.startswith("META#A#") for sk in sks
        )
        kinds = {r["kind"] for r in partition(tables.data, keys.entity_pk(T, "e1")) if "kind" in r}
        assert {"art.set", "metadata.written"} <= kinds

    def test_a_lost_alias_race_leaves_no_art_row(self, repo, art, tables):
        from domain.write_errors import ConditionFailed

        ctx = _ctx()
        _set_art(repo, art, ctx, write=_metadata_write())
        art.delete_all_for_entity(T, "e1")
        stale = _metadata_write(expected_latest=7, version=8)  # the alias is at 1, not 7
        with pytest.raises(ConditionFailed):
            _set_art(repo, art, _ctx(), write=stale)
        assert _art_rows(tables) == set() and _register(tables) == []

    def test_a_trashed_entity_refuses_the_whole_write(self, repo, art, tables):
        from domain.write_errors import EntityWriteError

        repo.soft_delete(T, "e1", ctx=_ctx())
        with pytest.raises(EntityWriteError) as info:
            _set_art(repo, art, _ctx(), write=_metadata_write())
        assert info.value.code == "ENTITY_TRASHED"
        assert _art_rows(tables) == set() and _register(tables) == []
        assert not any(sk.startswith("META#") for sk in _sks(tables))

    def test_an_oversize_metadata_value_leaves_no_art_row(self, repo, art, tables):
        from domain.metadata_write import MetadataWrite
        from domain.write_errors import EntityWriteError

        big = MetadataWrite(
            namespace=NS,
            alias={"production": 1, "latest": 1, "production_value": {"k": "a" * 300_000}},
            expected_latest=None,
            version=1,
            record={"value": {"k": "a" * 300_000}},
        )
        with pytest.raises(EntityWriteError) as info:
            _set_art(repo, art, _ctx(), write=big)
        assert info.value.code == "ENTITY_TOO_LARGE"
        assert _art_rows(tables) == set()

    def test_the_standalone_put_still_commits_its_own_transaction(
        self, art, repo, tables, transactions
    ):
        art.put(T, "e1", "poster", ctx=_ctx(), **_fields())
        assert len(transactions) == 1
        assert _art_rows(tables) == {"ART#poster"}

    def test_removal_clears_the_pointer_and_the_rows_together(
        self, repo, art, tables, transactions
    ):
        _set_art(repo, art, _ctx(), write=_metadata_write())
        ctx = _ctx()
        clear = _metadata_write(expected_latest=1, version=2)
        before = len(transactions)
        repo.write_metadata(
            T,
            "e1",
            [clear],
            ctx=ctx.child(1),
            extend=lambda w: art.stage_delete(w, T, "e1", "poster", ctx=ctx.child(2)),
        )
        assert len(transactions) - before == 1
        assert _art_rows(tables) == set() and _register(tables) == []
        kinds = [r.get("kind") for r in partition(tables.data, keys.entity_pk(T, "e1"))]
        assert "art.removed" in kinds
