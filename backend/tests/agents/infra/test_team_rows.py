"""Team-admin authority is read from the Teams row.

Team lookups go through the Teams service API, except authorization decisions,
which read the Teams rows directly. Team-admin authority gates writes to team
skills and team MCP servers, so it is a point read of the team-keys
``ADMIN#{userId}`` row under ``TENANT#{tenantId}#TEAM#{teamId}``. A DynamoDB
fault fails closed with TeamsUnavailable (503 with Retry-After, never an allow).
"""

from __future__ import annotations

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

TABLE = "m2-dev-teams"


@pytest.fixture()
def teams_table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("TEAMS_TABLE_NAME", TABLE)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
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
        table = ddb.Table(TABLE)
        table.put_item(Item={"PK": "TENANT#t-1#TEAM#team-a", "SK": "METADATA"})
        table.put_item(Item={"PK": "TENANT#t-1#TEAM#team-a", "SK": "ADMIN#lead"})
        yield table


def test_a_team_admin_row_grants_team_admin_authority(teams_table):
    from infra.team_rows import TeamRows

    rows = TeamRows()
    assert rows.is_team_admin(tenant_id="t-1", team_id="team-a", user_id="lead") is True
    assert rows.is_team_admin(tenant_id="t-1", team_id="team-a", user_id="member") is False


def test_another_tenants_admin_row_does_not_count(teams_table):
    from infra.team_rows import TeamRows

    assert TeamRows().is_team_admin(tenant_id="t-2", team_id="team-a", user_id="lead") is False


def test_missing_ids_are_not_admins(teams_table):
    from infra.team_rows import TeamRows

    rows = TeamRows()
    assert rows.is_team_admin(tenant_id="t-1", team_id="", user_id="lead") is False
    assert rows.is_team_admin(tenant_id="t-1", team_id="team-a", user_id="") is False


def test_a_dynamodb_fault_fails_closed(teams_table, monkeypatch):
    from infra.team_rows import TeamRows
    from infra.teams_client import TeamsUnavailable

    rows = TeamRows()

    def boom(**_kw):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "GetItem")

    monkeypatch.setattr(rows._table(), "get_item", boom, raising=False)
    monkeypatch.setattr(rows, "_table", lambda: type("T", (), {"get_item": staticmethod(boom)})())
    with pytest.raises(TeamsUnavailable):
        rows.is_team_admin(tenant_id="t-1", team_id="team-a", user_id="lead")


def test_no_table_configured_fails_closed(monkeypatch):
    from infra.team_rows import TeamRows
    from infra.teams_client import TeamsUnavailable

    monkeypatch.delenv("TEAMS_TABLE_NAME", raising=False)
    with pytest.raises(TeamsUnavailable):
        TeamRows().is_team_admin(tenant_id="t-1", team_id="team-a", user_id="lead")


def test_the_registry_routes_use_the_row_read():
    """Skills and MCP servers decide team-admin authority through TeamRows."""
    import inspect

    from api.routes import registry

    source = inspect.getsource(registry._team_admin)
    assert "TeamRows" in source and "TeamsClient" not in source


def test_the_teams_client_has_no_admin_check():
    from infra.teams_client import TeamsClient

    assert not hasattr(TeamsClient, "is_team_admin")
