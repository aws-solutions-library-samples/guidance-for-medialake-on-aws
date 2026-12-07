"""Teams cascade erasure.

Exercises ``TeamsRepository.erase_tenant_teams`` (the logic the teams deprovision
worker runs on ``TenantDeletionRequested``): permanently delete every team +
its members for the tenant, without touching another tenant's teams.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "teams")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE = "test-teams-deprovision"


def _create_table(dynamodb):
    return dynamodb.create_table(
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


def _repo(tenant_id: str):
    from infra.repositories import TeamsRepository

    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return TeamsRepository(table_name=TABLE, tenant_id=tenant_id, dynamodb_resource=dynamodb)


def _seed_team(repo, team_id: str, members: list[str]):
    from domain.models import TeamMetadata

    repo.create_team(TeamMetadata(tenant_id=repo.tenant_id, team_id=team_id, name=team_id), "admin")
    for uid in members:
        repo.add_member(team_id, uid, added_by="admin")


class TestEraseTenantTeams:
    @mock_aws
    def test_erases_all_teams_and_members_for_tenant(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-a")
        _seed_team(repo, "team-1", ["u-1", "u-2"])
        _seed_team(repo, "team-2", ["u-3"])

        result = repo.erase_tenant_teams()

        assert result["teams_deleted"] == 2
        assert result["members_deleted"] == 3
        # Nothing left for the tenant.
        remaining, _ = repo.list_teams(include_deleted=True)
        assert remaining == []

    @mock_aws
    def test_does_not_touch_other_tenants(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        _seed_team(_repo("t-a"), "team-a", ["u-1"])
        _seed_team(_repo("t-b"), "team-b", ["u-2"])

        _repo("t-a").erase_tenant_teams()

        # t-b's team survives.
        others, _ = _repo("t-b").list_teams(include_deleted=True)
        assert len(others) == 1
        assert others[0].team_id == "team-b"

    @mock_aws
    def test_empty_tenant_is_noop(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        result = _repo("t-none").erase_tenant_teams()
        assert result == {"teams_deleted": 0, "members_deleted": 0}
