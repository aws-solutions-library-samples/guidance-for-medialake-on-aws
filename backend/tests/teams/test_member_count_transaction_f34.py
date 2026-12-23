"""Membership row and ``member_count`` move together, exactly once.

``add_member`` writes the member row, the ``member_count`` increment and the
member's-teams projection in one TransactWriteItems, with the row write
conditional on absence, so a retried or duplicate add counts once and a crash
leaves neither half.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from teams.domain.models import TeamMetadata  # noqa: E402
from teams.infra.repositories import TeamsRepository  # noqa: E402

TABLE = "test-teams-f34"
TENANT = "t-f34"
TEAM = "tm-f34"


def _table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _repo() -> TeamsRepository:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return TeamsRepository(table_name=TABLE, tenant_id=TENANT, dynamodb_resource=ddb)


def _seed_team(repo: TeamsRepository) -> None:
    repo.create_team(TeamMetadata(tenant_id=TENANT, team_id=TEAM, name="Team A"), "u-creator")


def _count(repo: TeamsRepository) -> int:
    return repo.get_team(TEAM).member_count


class TestAddIsIdempotentAndAtomic:
    @mock_aws
    def test_duplicate_add_does_not_inflate_the_counter(self):
        _table()
        repo = _repo()
        _seed_team(repo)

        repo.add_member(TEAM, "u1", added_by="u-creator")
        again = repo.add_member(TEAM, "u1", added_by="u-creator")  # retry / duplicate

        assert again.user_id == "u1"
        assert _count(repo) == 1
        assert len(repo.list_members(TEAM)[0]) == 1

    @mock_aws
    def test_distinct_adds_each_count_once(self):
        _table()
        repo = _repo()
        _seed_team(repo)
        for uid in ("u1", "u2", "u3"):
            repo.add_member(TEAM, uid, added_by="u-creator")
        assert _count(repo) == 3

    @mock_aws
    def test_row_and_counter_are_one_transaction(self):
        _table()
        repo = _repo()
        _seed_team(repo)
        client = repo._client

        with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
            repo.add_member(TEAM, "u1", added_by="u-creator")

        items = spy.call_args.kwargs["TransactItems"]
        kinds = sorted(next(iter(i)) for i in items)
        # Member row, team counter and the member's-teams projection.
        assert kinds == ["Put", "Update", "Update"]
        put = next(i["Put"] for i in items if "Put" in i)
        assert put["ConditionExpression"] == "attribute_not_exists(PK)"
        # No separate, unconditional update_item follows the transaction.
        assert spy.call_count == 1

    @mock_aws
    def test_a_failed_transaction_writes_neither_row_nor_counter(self):
        """A failed transaction leaves neither the row nor the counter."""
        _table()
        repo = _repo()
        _seed_team(repo)
        from botocore.exceptions import ClientError

        boom = ClientError(
            {"Error": {"Code": "InternalServerError", "Message": "boom"}}, "TransactWriteItems"
        )
        with patch.object(repo._client, "transact_write_items", side_effect=boom):
            try:
                repo.add_member(TEAM, "u1", added_by="u-creator")
            except ClientError:
                pass
            else:  # pragma: no cover
                raise AssertionError("expected the write to fail")

        assert repo.get_member(TEAM, "u1") is None
        assert _count(repo) == 0


class TestRemoveIsAtomic:
    @mock_aws
    def test_remove_decrements_exactly_once_and_twice_is_a_noop(self):
        _table()
        repo = _repo()
        _seed_team(repo)
        repo.add_member(TEAM, "u1", added_by="u-creator")
        repo.add_member(TEAM, "u2", added_by="u-creator")

        repo.remove_member(TEAM, "u1")
        repo.remove_member(TEAM, "u1")  # double remove

        assert _count(repo) == 1
        assert repo.get_member(TEAM, "u1") is None
        assert repo.get_member(TEAM, "u2") is not None

    @mock_aws
    def test_remove_of_a_non_member_touches_nothing(self):
        _table()
        repo = _repo()
        _seed_team(repo)
        repo.add_member(TEAM, "u1", added_by="u-creator")

        repo.remove_member(TEAM, "ghost")

        assert _count(repo) == 1

    @mock_aws
    def test_drifted_zero_counter_still_removes_the_row(self):
        """Pre-existing drift (counter already 0 while a row exists) must not
        make the member unremovable, and the counter must not go negative."""
        table = _table()
        repo = _repo()
        _seed_team(repo)
        repo.add_member(TEAM, "u1", added_by="u-creator")
        table.update_item(
            Key={"PK": f"TENANT#{TENANT}#TEAM#{TEAM}", "SK": "META"},
            UpdateExpression="SET member_count = :z",
            ExpressionAttributeValues={":z": 0},
        )

        repo.remove_member(TEAM, "u1")

        assert repo.get_member(TEAM, "u1") is None
        assert _count(repo) == 0
