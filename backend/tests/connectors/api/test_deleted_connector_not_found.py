"""A deleted connector (tombstone) is not found, and nothing rewrites its record."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorRepository

TABLE = "test-connectors"
TENANT = "tenant-test"
CONNECTOR = "connector-1"
PK = f"TENANT#{TENANT}#CONNECTOR#{CONNECTOR}"


@pytest.fixture
def repository(monkeypatch):
    for name, value in {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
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
        repo = ConnectorRepository.__new__(ConnectorRepository)
        repo._connectors_table = table
        yield repo, table


def _put(table, status):
    table.put_item(
        Item={
            "PK": PK,
            "SK": "INFO",
            "connector_id": CONNECTOR,
            "tenant_id": TENANT,
            "status": status,
        }
    )


def test_get_connector_reads_a_tombstone_as_absent(repository):
    repo, table = repository
    _put(table, "deleted")
    assert repo.get_connector(CONNECTOR, TENANT) is None


def test_get_connector_still_returns_a_live_record(repository):
    repo, table = repository
    _put(table, "active")
    assert repo.get_connector(CONNECTOR, TENANT)["status"] == "active"


def test_update_connector_does_not_rewrite_a_tombstone(repository):
    repo, table = repository
    _put(table, "deleted")
    assert repo.update_connector(TENANT, CONNECTOR, {"status": "active"}, "user") is None
    assert table.get_item(Key={"PK": PK, "SK": "INFO"})["Item"]["status"] == "deleted"


def test_update_connector_still_updates_a_live_record(repository):
    repo, table = repository
    _put(table, "active")
    updated = repo.update_connector(TENANT, CONNECTOR, {"status": "paused"}, "user")
    assert updated["status"] == "paused"
