"""Property-based tests for Users Service tenant-scoped PK construction.

Tenant-Scoped PK Construction (Users Service) — for any tenant_id and
user_id pair, the Users repository SHALL write the profile seed under
``TENANT#{tenant_id}#USER#{user_id}``. (Settings and favorites live in the Me
service and are covered there.)

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Tenant IDs: realistic tenant identifiers
tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{4,16}", fullmatch=True)

# User IDs: UUID-like strings
user_id_strategy = st.from_regex(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

TABLE_NAME = "test-users-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_dynamodb_table():
    """Create the mocked DynamoDB Users table for Users Service."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.create_table(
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
    return table


def _get_all_items(table) -> list[dict]:
    """Scan all items from the table."""
    response = table.scan()
    return response.get("Items", [])


def _get_repository(table_name: str, tenant_id: str = "default"):
    """Import and instantiate UserRepository."""
    from users.infra.repositories import UserRepository

    return UserRepository(table_name=table_name, tenant_id=tenant_id)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTenantScopedPKConstruction:
    """Tenant-Scoped PK Construction (Users Service).

    For any tenant_id and user_id pair, save_profile writes the profile seed
    under ``TENANT#{tenant_id}#USER#{user_id}``.

    """

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_save_profile_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        save_profile writes PK as TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _get_repository(TABLE_NAME, tenant_id)
        repo.save_profile(user_id, display_name="Test User")

        items = _get_all_items(table)
        profile_items = [i for i in items if i["SK"] == "PROFILE"]
        assert len(profile_items) == 1
        assert profile_items[0]["PK"] == expected_pk
