"""Moto-backed tests for the conditional mirror and alias primitives.

The META#CORE ``metadata`` mirror used to be rewritten as a whole map from a
copy read earlier in the request, and alias rows were moved unconditionally. Two
writers on different namespaces reverted each other, ``latest``/``production``
could move backwards, and a promote could clear a candidate written after it
read the alias. These tests pin the replacements against DynamoDB semantics.
"""

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"
T, A = "t1", "a1"
PK = f"TENANT#{T}#ASSET#{A}"


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        r = AssetRepository(TABLE)
        r._table.put_item(Item={"PK": PK, "SK": "META#CORE", "asset_id": A, "title": "Clip"})
        yield r


def _core(repo):
    return repo.find_meta_core(T, A)


def _alias(repo, ns):
    return repo.get_meta_alias(T, A, ns) or {}


# -- mirror writes ------------------------------------------------------------


def test_mirror_write_creates_the_map_when_the_core_has_none(repo):
    repo.set_meta_mirror(T, A, {"dc": {"title": "x"}})
    assert _core(repo)["metadata"] == {"dc": {"title": "x"}}


def test_mirror_writes_to_different_namespaces_both_survive(repo):
    """The lost update: each writer rewrote the whole map from its own stale copy."""
    repo.set_meta_mirror(T, A, {"technical": {"format": "MPEG-4"}})
    repo.set_meta_mirror(T, A, {"dc": {"title": "x"}}, {"updated_by": "u1"})
    core = _core(repo)
    assert core["metadata"] == {"technical": {"format": "MPEG-4"}, "dc": {"title": "x"}}
    assert core["updated_by"] == "u1"


def test_a_namespace_name_with_dots_is_one_key(repo):
    repo.set_meta_mirror(T, A, {"audio.transcript": {"lang": "en"}})
    assert _core(repo)["metadata"] == {"audio.transcript": {"lang": "en"}}


def test_mirror_write_on_a_missing_asset_is_a_conflict(repo):
    from infra.repositories import WriteConflict

    with pytest.raises(WriteConflict):
        repo.set_meta_mirror(T, "gone", {"dc": {"title": "x"}})


def test_the_whole_map_can_not_be_replaced_through_core_updates(repo):
    with pytest.raises(ValueError, match="metadata map"):
        repo.set_meta_mirror(T, A, {}, {"metadata": {}})


# -- alias advances -----------------------------------------------------------


def test_advance_moves_slot_latest_and_mirror_together(repo):
    state = repo.advance_meta_alias(
        T, A, "dc", version=1, slot="production", updated_at="t", mirror_value={"v": 1}
    )
    assert state == "advanced"
    assert _alias(repo, "dc")["production"] == 1
    assert _alias(repo, "dc")["latest"] == 1
    assert _core(repo)["metadata"]["dc"] == {"v": 1}


def test_a_late_older_production_write_is_superseded(repo):
    """Two writers allocate v2 and v3; v3's alias move lands first."""
    repo.advance_meta_alias(
        T, A, "dc", version=3, slot="production", updated_at="t", mirror_value={"v": 3}
    )
    state = repo.advance_meta_alias(
        T, A, "dc", version=2, slot="production", updated_at="t", mirror_value={"v": 2}
    )
    assert state == "superseded"
    assert _alias(repo, "dc")["production"] == 3
    assert _alias(repo, "dc")["latest"] == 3
    assert _core(repo)["metadata"]["dc"] == {"v": 3}


def test_an_older_production_write_still_advances_past_a_newer_candidate(repo):
    """v3 is a held candidate; v2 passes the gate later. Production moves to v2,
    latest stays at v3 so the next write still allocates above the history."""
    repo.advance_meta_alias(
        T, A, "dc", version=1, slot="production", updated_at="t", mirror_value={"v": 1}
    )
    repo.advance_meta_alias(T, A, "dc", version=3, slot="candidate", updated_at="t")
    state = repo.advance_meta_alias(
        T, A, "dc", version=2, slot="production", updated_at="t", mirror_value={"v": 2}
    )
    assert state == "slot_only"
    alias = _alias(repo, "dc")
    assert (alias["production"], alias["candidate"], alias["latest"]) == (2, 3, 3)
    assert _core(repo)["metadata"]["dc"] == {"v": 2}


def test_a_candidate_advance_never_touches_the_mirror(repo):
    repo.advance_meta_alias(
        T, A, "dc", version=1, slot="production", updated_at="t", mirror_value={"v": 1}
    )
    repo.advance_meta_alias(
        T, A, "dc", version=2, slot="candidate", updated_at="t", mirror_value={"v": 2}
    )
    assert _core(repo)["metadata"]["dc"] == {"v": 1}
    assert _alias(repo, "dc")["candidate"] == 2


def test_advance_on_a_missing_asset_is_a_conflict(repo):
    from infra.repositories import WriteConflict

    with pytest.raises(WriteConflict):
        repo.advance_meta_alias(
            T, "gone", "dc", version=1, slot="production", updated_at="t", mirror_value={"v": 1}
        )
    assert repo.get_meta_alias(T, "gone", "dc") is None


# -- promote / rollback -------------------------------------------------------


def _seed(repo):
    repo.advance_meta_alias(
        T, A, "dc", version=1, slot="production", updated_at="t", mirror_value={"v": 1}
    )
    repo.advance_meta_alias(T, A, "dc", version=2, slot="candidate", updated_at="t")
    repo.set_meta_mirror(T, A, {"technical": {"format": "MPEG-4"}})


def test_promote_moves_alias_and_only_its_mirror_entry(repo):
    _seed(repo)
    repo.repoint_alias_and_mirror(
        T,
        A,
        "dc",
        alias_updates={"production": 2, "candidate": None, "updated_at": "t2"},
        core_updates={"updated_by": "u2", "updated_at": "t2"},
        mirror_value={"v": 2},
        expected_production=1,
        expected_candidate=2,
    )
    alias = _alias(repo, "dc")
    assert alias["production"] == 2 and "candidate" not in alias
    assert _core(repo)["metadata"] == {"dc": {"v": 2}, "technical": {"format": "MPEG-4"}}


def test_promote_fails_when_production_moved_since_the_read(repo):
    from infra.repositories import WriteConflict

    _seed(repo)
    with pytest.raises(WriteConflict):
        repo.repoint_alias_and_mirror(
            T,
            A,
            "dc",
            alias_updates={"production": 2, "updated_at": "t2"},
            core_updates={"updated_at": "t2"},
            mirror_value={"v": 2},
            expected_production=0,
        )
    assert _alias(repo, "dc")["production"] == 1
    assert _core(repo)["metadata"]["dc"] == {"v": 1}


def test_promote_can_not_clear_a_candidate_written_after_its_read(repo):
    from infra.repositories import WriteConflict

    _seed(repo)
    repo.advance_meta_alias(T, A, "dc", version=3, slot="candidate", updated_at="t")
    with pytest.raises(WriteConflict):
        repo.repoint_alias_and_mirror(
            T,
            A,
            "dc",
            alias_updates={"production": 2, "candidate": None, "updated_at": "t2"},
            core_updates={"updated_at": "t2"},
            mirror_value={"v": 2},
            expected_production=1,
            expected_candidate=2,
        )
    assert _alias(repo, "dc")["candidate"] == 3


def test_first_promote_expects_no_production(repo):
    repo.advance_meta_alias(T, A, "dc", version=1, slot="candidate", updated_at="t")
    repo.repoint_alias_and_mirror(
        T,
        A,
        "dc",
        alias_updates={"production": 1, "candidate": None, "updated_at": "t2"},
        core_updates={"updated_at": "t2"},
        mirror_value={"v": 1},
        expected_production=None,
        expected_candidate=1,
    )
    assert _alias(repo, "dc")["production"] == 1
    assert _core(repo)["metadata"]["dc"] == {"v": 1}


# -- expected-version alias moves (descriptive.base edits) --------------------


def test_an_expected_version_move_lands_when_production_is_unchanged(repo):
    repo.advance_meta_alias(
        T,
        A,
        "descriptive.base",
        version=1,
        slot="production",
        updated_at="t",
        mirror_value={"tags": ["a"]},
        expected_production=0,
    )
    state = repo.advance_meta_alias(
        T,
        A,
        "descriptive.base",
        version=2,
        slot="production",
        updated_at="t",
        mirror_value={"tags": ["a", "b"]},
        expected_production=1,
    )
    assert state == "advanced"
    assert _alias(repo, "descriptive.base")["production"] == 2
    assert _core(repo)["metadata"]["descriptive.base"] == {"tags": ["a", "b"]}


def test_an_expected_version_move_is_refused_after_a_concurrent_write(repo):
    """Two editors read v1; the second to land must not overwrite the first."""
    from infra.repositories import MetaAliasMoved

    repo.advance_meta_alias(
        T,
        A,
        "descriptive.base",
        version=1,
        slot="production",
        updated_at="t",
        mirror_value={"tags": ["a"]},
    )
    repo.advance_meta_alias(
        T,
        A,
        "descriptive.base",
        version=2,
        slot="production",
        updated_at="t",
        mirror_value={"tags": ["a", "b"]},
        expected_production=1,
    )
    with pytest.raises(MetaAliasMoved):
        repo.advance_meta_alias(
            T,
            A,
            "descriptive.base",
            version=3,
            slot="production",
            updated_at="t",
            mirror_value={"tags": ["a", "c"]},
            expected_production=1,
        )
    assert _alias(repo, "descriptive.base")["production"] == 2
    assert _core(repo)["metadata"]["descriptive.base"] == {"tags": ["a", "b"]}


def test_expected_none_is_refused_once_production_exists(repo):
    from infra.repositories import MetaAliasMoved

    repo.advance_meta_alias(
        T,
        A,
        "descriptive.base",
        version=1,
        slot="production",
        updated_at="t",
        mirror_value={"tags": ["a"]},
    )
    with pytest.raises(MetaAliasMoved):
        repo.advance_meta_alias(
            T,
            A,
            "descriptive.base",
            version=2,
            slot="production",
            updated_at="t",
            mirror_value={"tags": ["z"]},
            expected_production=0,
        )
