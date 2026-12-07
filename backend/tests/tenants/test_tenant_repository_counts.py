"""Tests for MemberRepository.count_members and TeamsCountRepository.count_teams.

Covers:
  1. MemberRepository.count_members returns correct count
  2. MemberRepository.count_members returns 0 for empty tenant
  3. TeamsCountRepository.count_teams returns correct count for active teams
  4. TeamsCountRepository.count_teams returns 0 for tenant with no teams
  5. TeamsCountRepository.count_teams excludes soft-deleted teams

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

USERS_TABLE = "test-users-table"
TEAMS_TABLE = "test-teams-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_users_table():
    """Create the mocked DynamoDB Users table with GSI1."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE,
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


def _create_teams_table():
    """Create the mocked DynamoDB Teams table with GSI1."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TEAMS_TABLE,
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


def _member_repo():
    from infra.repository import MemberRepository

    return MemberRepository(USERS_TABLE)


def _teams_repo():
    from infra.repository import TeamsCountRepository

    return TeamsCountRepository(TEAMS_TABLE)


def _seed_members(table, tenant_id: str, count: int):
    """Seed member records for a tenant via GSI1."""
    for i in range(count):
        table.put_item(
            Item={
                "PK": f"USER#user-{i:03d}",
                "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
                "GSI1PK": f"TENANT#{tenant_id}",
                "GSI1SK": f"MEMBER#user-{i:03d}",
                "entityType": "TENANT_MEMBERSHIP",
                "userId": f"user-{i:03d}",
                "tenantId": tenant_id,
                "role": "viewer",
            }
        )


def _seed_teams(table, tenant_id: str, team_specs: list[tuple[str, str]]):
    """Seed team records: list of (team_id, status) tuples."""
    for team_id, status in team_specs:
        table.put_item(
            Item={
                "PK": f"TEAM#{team_id}",
                "SK": "META",
                "GSI1PK": f"TENANT#{tenant_id}#TEAMS",
                "GSI1SK": f"TEAM#{team_id}",
                "entityType": "TEAM",
                "teamId": team_id,
                "tenantId": tenant_id,
                "status": status,
                "name": f"Team {team_id}",
            }
        )


# =========================================================================
# MemberRepository.count_members
# =========================================================================


class TestMemberRepositoryCountMembers:
    """Tests for MemberRepository.count_members."""

    @mock_aws
    def test_count_members_returns_correct_count(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_users_table()
        repo = _member_repo()

        _seed_members(table, "t-acme", 5)

        assert repo.count_members("t-acme") == 5

    @mock_aws
    def test_count_members_returns_zero_for_empty_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_users_table()
        repo = _member_repo()

        assert repo.count_members("t-empty") == 0

    @mock_aws
    def test_count_members_only_counts_target_tenant(self):
        """Members from other tenants should not be counted."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_users_table()
        repo = _member_repo()

        _seed_members(table, "t-acme", 3)
        _seed_members(table, "t-other", 7)

        assert repo.count_members("t-acme") == 3
        assert repo.count_members("t-other") == 7

    def test_count_members_returns_zero_when_table_is_none(self):
        """When table_name is empty, count_members should return 0."""
        from infra.repository import MemberRepository

        repo = MemberRepository("")
        assert repo.count_members("t-acme") == 0


# =========================================================================
# TeamsCountRepository.count_teams
# =========================================================================


class TestTeamsCountRepositoryCountTeams:
    """Tests for TeamsCountRepository.count_teams."""

    @mock_aws
    def test_count_teams_returns_correct_count_for_active_teams(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_teams_table()
        repo = _teams_repo()

        _seed_teams(
            table,
            "t-acme",
            [
                ("team-1", "active"),
                ("team-2", "active"),
                ("team-3", "active"),
            ],
        )

        assert repo.count_teams("t-acme") == 3

    @mock_aws
    def test_count_teams_returns_zero_for_tenant_with_no_teams(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_teams_table()
        repo = _teams_repo()

        assert repo.count_teams("t-empty") == 0

    @mock_aws
    def test_count_teams_excludes_soft_deleted_teams(self):
        """Only active teams should be counted; deleted/archived teams excluded."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_teams_table()
        repo = _teams_repo()

        _seed_teams(
            table,
            "t-acme",
            [
                ("team-1", "active"),
                ("team-2", "deleted"),
                ("team-3", "active"),
                ("team-4", "archived"),
            ],
        )

        assert repo.count_teams("t-acme") == 2

    def test_count_teams_returns_zero_when_table_is_none(self):
        """When table_name is empty, count_teams should return 0."""
        from infra.repository import TeamsCountRepository

        repo = TeamsCountRepository("")
        assert repo.count_teams("t-acme") == 0
