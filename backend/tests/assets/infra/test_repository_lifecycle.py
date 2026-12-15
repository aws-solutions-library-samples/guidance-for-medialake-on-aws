"""Moto-backed tests for conditional lifecycle writes and hold history rows."""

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
        r._table.put_item(
            Item={
                "PK": PK,
                "SK": "META#CORE",
                "entity_type": "asset_core",
                "asset_id": A,
                "status": "active",
            }
        )
        yield r


def test_first_command_on_an_item_without_rev_expects_zero_and_sets_one(repo):
    core = repo.apply_lifecycle(T, A, expected_rev=0, updates={"status": "archived"})
    assert core["status"] == "archived"
    assert core["rev"] == 1


def test_a_stale_rev_is_a_conflict_and_writes_nothing(repo):
    from infra.repositories import RevisionConflict

    repo.apply_lifecycle(T, A, expected_rev=0, updates={"status": "archived"})
    with pytest.raises(RevisionConflict):
        repo.apply_lifecycle(T, A, expected_rev=0, updates={"status": "trashed"})
    assert repo.find_meta_core(T, A)["status"] == "archived"


def test_none_values_are_removed(repo):
    repo.apply_lifecycle(T, A, expected_rev=0, updates={"status": "trashed", "purge_at": 99})
    core = repo.apply_lifecycle(
        T, A, expected_rev=1, updates={"status": "active", "purge_at": None}
    )
    assert "purge_at" not in core
    assert core["rev"] == 2


def test_a_hold_row_is_written_with_the_core_and_hidden_from_the_tree(repo):
    row = {"hold_id": "h1", "kind": "legal", "reason": "case", "placed_by": "admin"}
    repo.apply_lifecycle(
        T, A, expected_rev=0, updates={"holds": {"h1": {"kind": "legal"}}}, hold_row=row
    )
    assert repo.list_holds(T, A)[0]["reason"] == "case"
    assert all(r.get("entity_type") != "asset_hold" for r in repo.get_asset_tree(T, A))


def test_a_conflicting_hold_command_writes_no_hold_row(repo):
    from infra.repositories import RevisionConflict

    repo.apply_lifecycle(T, A, expected_rev=0, updates={"status": "active"})
    with pytest.raises(RevisionConflict):
        repo.apply_lifecycle(
            T,
            A,
            expected_rev=0,
            updates={"holds": {"h1": {}}},
            hold_row={"hold_id": "h1", "kind": "legal"},
        )
    assert repo.list_holds(T, A) == []


def test_release_stamps_the_history_row(repo):
    repo.apply_lifecycle(
        T,
        A,
        expected_rev=0,
        updates={"holds": {"h1": {"kind": "legal"}}},
        hold_row={"hold_id": "h1", "kind": "legal"},
    )
    repo.apply_lifecycle(
        T,
        A,
        expected_rev=1,
        updates={"holds": {}},
        release_hold=("h1", {"released_by": "admin", "released_at": "t"}),
    )
    assert repo.list_holds(T, A)[0]["released_by"] == "admin"
    assert repo.find_meta_core(T, A)["holds"] == {}


def test_a_missing_asset_is_a_conflict(repo):
    from infra.repositories import RevisionConflict

    with pytest.raises(RevisionConflict):
        repo.apply_lifecycle(T, "gone", expected_rev=0, updates={"status": "archived"})


def test_doc_seq_is_monotonic_and_lives_off_the_core(repo):
    assert repo.current_doc_seq(T, A) is None
    assert [repo.next_doc_seq(T, A) for _ in range(3)] == [1, 2, 3]
    assert repo.current_doc_seq(T, A) == 3
    assert repo.next_doc_seq(T, "fresh") == 1
    # Overlapping index events for an erased asset leave the counter past 1; it still goes.
    assert repo.next_doc_seq(T, "fresh") == 2
    repo.discard_doc_seq(T, "fresh")
    assert repo.current_doc_seq(T, "fresh") is None
    repo.discard_doc_seq(T, "fresh")  # already gone: no error
    # Never on META#CORE: the segment indexer's stream filter matches core writes.
    assert "doc_seq" not in repo.find_meta_core(T, A)
    assert all(r.get("entity_type") != "asset_seq" for r in repo.get_asset_tree(T, A))
