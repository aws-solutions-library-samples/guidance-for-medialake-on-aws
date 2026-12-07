"""Per-team administration (ABAC grant).

A per-team admin grant is a team-scoped relationship (no role enum): granting it
lets a user administer THAT team; it never confers authority over another team
(AC #2). Exercises the repo grant/revoke/is_team_admin + list.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "teams")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE = "test-teams-admin-abac"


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
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _repo(tenant_id: str):
    from infra.repositories import TeamsRepository

    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return TeamsRepository(table_name=TABLE, tenant_id=tenant_id, dynamodb_resource=dynamodb)


class TestTeamAdminAbacGrant:
    @mock_aws
    def test_grant_then_is_team_admin(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-1")
        repo.add_team_admin("team-a", "u-1", granted_by="admin")
        assert repo.is_team_admin("team-a", "u-1") is True

    @mock_aws
    def test_grant_is_scoped_to_the_team_only(self):
        # AC #2: a team-a admin is NOT an admin of team-b.
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-1")
        repo.add_team_admin("team-a", "u-1", granted_by="admin")
        assert repo.is_team_admin("team-a", "u-1") is True
        assert repo.is_team_admin("team-b", "u-1") is False

    @mock_aws
    def test_revoke_removes_grant(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-1")
        repo.add_team_admin("team-a", "u-1", granted_by="admin")
        repo.remove_team_admin("team-a", "u-1")
        assert repo.is_team_admin("team-a", "u-1") is False

    @mock_aws
    def test_list_team_admins(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-1")
        repo.add_team_admin("team-a", "u-1", granted_by="admin")
        repo.add_team_admin("team-a", "u-2", granted_by="admin")
        assert set(repo.list_team_admins("team-a")) == {"u-1", "u-2"}

    @mock_aws
    def test_grant_not_visible_across_tenants(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        _repo("t-1").add_team_admin("team-a", "u-1", granted_by="admin")
        # Same team id, different tenant → not an admin (tenant-partitioned).
        assert _repo("t-2").is_team_admin("team-a", "u-1") is False

    @mock_aws
    def test_erased_with_team_partition(self):
        # The per-team admin grant is erased by the tenant cascade.
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        repo = _repo("t-1")
        from domain.models import TeamMetadata

        repo.create_team(TeamMetadata(tenant_id="t-1", team_id="team-a", name="A"), "admin")
        repo.add_team_admin("team-a", "u-1", granted_by="admin")
        repo.erase_tenant_teams()
        assert repo.is_team_admin("team-a", "u-1") is False
