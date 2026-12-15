"""Shared moto fixtures for the webhooks suite: the table (with both GSIs), bucket, bus."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "ml2-dev-webhooks"
BUCKET = "ml2-dev-runtime-data"
BODY_KEY = "arn:aws:kms:us-east-1:111122223333:key/11111111-2222-3333-4444-555555555555"
BUS = "ml2-dev-bus"


def create_table(ddb) -> None:
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": n, "AttributeType": "S"}
            for n in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": name,
                "KeySchema": [
                    {"AttributeName": f"{name}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{name}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
            for name in ("GSI1", "GSI2")
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def moto_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("WEBHOOKS_TABLE", TABLE)
    monkeypatch.setenv("WEBHOOKS_BODY_BUCKET", BUCKET)
    monkeypatch.setenv("EVENT_BUS_NAME", BUS)
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        create_table(ddb)
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        boto3.client("events", region_name="us-east-1").create_event_bus(Name=BUS)
        yield ddb
