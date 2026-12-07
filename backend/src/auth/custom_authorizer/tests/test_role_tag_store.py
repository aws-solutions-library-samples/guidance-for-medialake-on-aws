"""DynamoRoleTagCache: role tags in the auth table, expiring with a TTL."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from strategies.proof_cache import DynamoRoleTagCache

ROLE = "m2-dev-AssetServiceStack-AssetsApiFnServiceRole-ABC"


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        yield ddb.create_table(
            TableName="auth",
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


def test_tags_round_trip(table):
    c = DynamoRoleTagCache(table, clock=lambda: 1000.0)
    c.put(ROLE, {"MediaLakeServiceCaller": "true", "TenantId": "t1"})
    assert c.get(ROLE) == {"MediaLakeServiceCaller": "true", "TenantId": "t1"}


def test_an_expired_row_is_a_miss(table):
    DynamoRoleTagCache(table, clock=lambda: 1000.0).put(ROLE, {"MediaLakeServiceCaller": "true"})
    assert DynamoRoleTagCache(table, clock=lambda: 1000.0 + 301).get(ROLE) is None


def test_the_row_has_a_ttl(table):
    DynamoRoleTagCache(table, clock=lambda: 1000.0).put(ROLE, {"MediaLakeServiceCaller": "true"})
    item = table.get_item(Key={"PK": f"ROLETAGS#{ROLE}", "SK": "ROLETAGS"})["Item"]
    assert int(item["ttl"]) >= 1300
