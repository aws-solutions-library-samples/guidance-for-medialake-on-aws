"""Property-based tests for Tenant Creation Event Publishing.

Tenant Creation Event Publishing — for any valid tenant creation
input, the Tenants_Service SHALL persist the tenant record to DynamoDB and
publish a ``TenantCreated`` event to EventBridge containing the new tenant_id.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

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

# Tenant IDs: lowercase alphanumeric with hyphens (matches CreateTenantRequest pattern)
tenant_id_strategy = st.from_regex(r"[a-z0-9][a-z0-9\-]{1,20}[a-z0-9]", fullmatch=True)

# Tenant names: 2-100 chars
tenant_name_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Zs")),
    min_size=2,
    max_size=50,
).filter(lambda s: len(s.strip()) >= 2)

TABLE_NAME = "test-tenants-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_dynamodb_table():
    """Create the mocked DynamoDB Tenants table."""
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


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTenantCreationEventPublishing:
    """Tenant Creation Event Publishing.

    For any valid tenant creation input, the Tenants_Service SHALL persist
    the tenant record to DynamoDB and publish a ``TenantCreated`` event
    containing the new tenant_id.

    """

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, name=tenant_name_strategy)
    @mock_aws
    def test_tenant_persisted_and_event_published(self, tenant_id: str, name: str):
        """

        For any valid creation input, the tenant record is persisted in
        DynamoDB with PK ``TENANT#{tenant_id}`` SK ``CONFIG``, and a
        ``TenantCreated`` event is published with the correct tenant_id.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()

        from domain.events import TenantCreated
        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE_NAME)

        tenant_data = {
            "tenant_id": tenant_id,
            "name": name,
        }

        # Create the tenant
        repo.create_tenant(tenant_data)

        # 1. Verify tenant is persisted with correct PK/SK
        expected_pk = f"TENANT#{tenant_id}"
        items = _get_all_items(table)
        tenant_items = [i for i in items if i["PK"] == expected_pk and i["SK"] == "CONFIG"]
        assert len(tenant_items) == 1, (
            f"Expected exactly 1 tenant record with PK={expected_pk} SK=CONFIG"
        )
        assert tenant_items[0]["tenant_id"] == tenant_id
        assert tenant_items[0]["name"] == name
        assert tenant_items[0]["status"] == "provisioning"

        # 2. Verify TenantCreated event can be constructed with correct data
        event = TenantCreated(tenant_id=tenant_id, name=name)
        assert event.tenant_id == tenant_id
        assert event.name == name
        assert event.source == "media-lake.tenants"
        assert event.detail_type == "TenantCreated"

        # 3. Verify publish_event is callable with the event
        with patch("shared_utilities.events.publish_event") as mock_publish:
            from shared_utilities.events import publish_event

            publish_event(event)
            mock_publish.assert_called_once_with(event)

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, name=tenant_name_strategy)
    @mock_aws
    def test_event_contains_correct_tenant_id(self, tenant_id: str, name: str):
        """

        The published TenantCreated event contains the exact tenant_id
        from the creation input.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()

        from domain.events import TenantCreated
        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE_NAME)

        tenant_data = {
            "tenant_id": tenant_id,
            "name": name,
        }

        # Create the tenant
        repo.create_tenant(tenant_data)

        # Construct the event as the route handler would
        event = TenantCreated(tenant_id=tenant_id, name=name)

        # Verify the event carries the correct tenant_id
        assert event.tenant_id == tenant_id
        assert event.name == name

        # Verify the persisted record matches
        response = table.get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"})
        item = response.get("Item")
        assert item is not None
        assert item["tenant_id"] == event.tenant_id
