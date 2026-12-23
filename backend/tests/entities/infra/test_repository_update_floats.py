"""EntityRepository.update must decimalize floats before writing to DynamoDB.

Regression for a live 500: a metadata patch carrying a float — a location's
``coordinates`` {lat, lon}, a confidence score, any numeric field — reached
``update_item``'s ExpressionAttributeValues unconverted and raised
"Float types are not supported. Use Decimal types instead." Every other write
in the repository runs values through ``_to_decimal``; ``update`` was the one
that did not. Surfaced by driving the deployed app (map-art seeding on a
Location entity).

Uses a real (moto) table so the assertion is the boto3 marshalling that
actually rejected the float, not a mock that would accept anything.
"""

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from tests._support.activity import make_test_ctx

TABLE = "test-entities-table"
_TENANT = "tenant-abc"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)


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
        import infra.entity_writes as _writes_mod
        import infra.repositories as _repo_mod

        _writes_mod._client_cache = None

        _repo_mod._dynamodb_resource = None
        from infra.repositories import EntityRepository

        r = EntityRepository()
        r.create(
            {
                "tenant_id": _TENANT,
                "entity_id": "e-1",
                "entity_type_id": "location",
                "name": "HQ",
                "status": "active",
            },
            ctx=make_test_ctx(),
        )
        yield r


def test_metadata_is_not_writable_through_core_update(repo):
    """Metadata lives in namespace rows now; a CORE update carrying it is refused."""
    with pytest.raises(ValueError):
        repo.update(_TENANT, "e-1", {"metadata": {"ns": {"lat": 1.5}}}, ctx=make_test_ctx())


def test_update_with_a_top_level_float_persists(repo):
    updated = repo.update(_TENANT, "e-1", {"confidence": 0.87}, ctx=make_test_ctx())
    assert updated is not None
    assert updated["confidence"] == Decimal("0.87")


def test_update_still_stamps_provenance_and_leaves_strings_untouched(repo):
    updated = repo.update(_TENANT, "e-1", {"name": "New HQ"}, ctx=make_test_ctx("qa-2"))
    assert updated["name"] == "New HQ"
    assert updated["updated_by"] == "qa-2"
    assert "updated_at" in updated
