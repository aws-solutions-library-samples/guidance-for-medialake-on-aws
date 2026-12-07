"""The shared caller-proof cache in the auth table (service-caller-proof design).

A verified proof is shared across authorizer containers so only the first one to
see a proof calls STS. Rows carry a hash of the proof, never the proof, and
expire with it.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.caller_proof import ProvenCaller

from strategies.proof_cache import DynamoProofCache

KEY = "a" * 64
CALLER = ProvenCaller(
    account="123456789012", role_name="r1", arn="arn:aws:sts::123456789012:assumed-role/r1/s"
)


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = ddb.create_table(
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
        yield t


def test_a_stored_proof_is_read_back(table):
    cache = DynamoProofCache(table)
    cache.put(KEY, 1_800_000_000.5, CALLER)
    assert cache.get(KEY) == (1_800_000_000.5, CALLER)


def test_the_row_holds_the_hash_and_expires_with_the_proof(table):
    DynamoProofCache(table).put(KEY, 1_800_000_000.5, CALLER)
    item = table.get_item(Key={"PK": f"PROOF#{KEY}", "SK": "PROOF"})["Item"]
    assert int(item["ttl"]) >= 1_800_000_000
    assert "sts." not in str(item)


def test_an_unknown_proof_is_a_miss(table):
    assert DynamoProofCache(table).get("b" * 64) is None


def test_a_key_that_is_not_a_hash_is_never_read_or_written():
    class RecordingTable:
        def __init__(self):
            self.calls = []

        def get_item(self, **kw):
            self.calls.append(("get_item", kw))
            return {}

        def put_item(self, **kw):
            self.calls.append(("put_item", kw))

    table = RecordingTable()
    cache = DynamoProofCache(table)
    cache.put("SERVICE#agents-api", 1_800_000_000, CALLER)
    assert cache.get("SERVICE#agents-api") is None
    assert table.calls == []
