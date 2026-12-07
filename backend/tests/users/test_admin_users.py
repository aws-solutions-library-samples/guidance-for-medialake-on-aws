"""Admin CRUD unit tests for Users Service.

Tests verify:
- save_profile creates the profile seed with a tenant-scoped PK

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

TABLE_NAME = "test-users-table"


def _create_table():
    """Create the mocked DynamoDB table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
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


def _repo(tenant_id: str = "default"):
    from users.infra.repositories import UserRepository

    return UserRepository(table_name=TABLE_NAME, tenant_id=tenant_id)


def _scan(table) -> list[dict]:
    return table.scan().get("Items", [])


class TestSaveProfile:
    """Save_profile uses tenant-scoped PK."""

    @mock_aws
    def test_save_profile_creates_tenant_scoped_pk(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-alpha", "user-001"

        repo = _repo(tenant_id)
        result = repo.save_profile(user_id, display_name="Alice", email="alice@example.com")

        # save_profile returns stripped item (no PK/SK/entityType) with snake_case keys
        assert result["display_name"] == "Alice"
        assert result["email"] == "alice@example.com"
        assert result["user_id"] == user_id
        assert result["tenant_id"] == tenant_id

        items = [i for i in _scan(table) if i["SK"] == "PROFILE"]
        assert len(items) == 1
        assert items[0]["PK"] == f"TENANT#{tenant_id}#USER#{user_id}"
