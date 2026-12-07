"""Property-based tests for tenant isolation in queries.

**Tenant Isolation in Queries** — For any two distinct tenants A
and B, listing integrations for A never returns B's integrations, and querying
audit logs for A never returns B's records.

"""

from __future__ import annotations

import time
from datetime import datetime

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE_NAME = "test-tenant-isolation"

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

integration_name_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)


# ---------------------------------------------------------------------------
# Table creation helper (same pattern as test_repository.py)
# ---------------------------------------------------------------------------


def _create_integrations_table():
    """Create the integrations DynamoDB table with PK/SK + 3 GSIs."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    gsi_attr_defs = []
    gsis = []
    for i in range(1, 4):
        pk_name = f"GSI{i}PK"
        sk_name = f"GSI{i}SK"
        gsi_attr_defs.extend(
            [
                {"AttributeName": pk_name, "AttributeType": "S"},
                {"AttributeName": sk_name, "AttributeType": "S"},
            ]
        )
        gsis.append(
            {
                "IndexName": f"GSI{i}",
                "KeySchema": [
                    {"AttributeName": pk_name, "KeyType": "HASH"},
                    {"AttributeName": sk_name, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )

    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            *gsi_attr_defs,
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env_vars(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("INTEGRATIONS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_integration(tenant_id: str, integration_id: str, name: str):
    from integrations.domain.models import (
        AuthMethod,
        Integration,
        IntegrationStatus,
        IntegrationType,
    )

    now = datetime.now(tz=None)
    return Integration(
        tenant_id=tenant_id,
        integration_id=integration_id,
        name=name,
        display_name=f"Display {name}",
        description="Test integration",
        type=IntegrationType.INFERENCE_PROVIDER,
        provider="openai",
        auth_method=AuthMethod.API_KEY,
        secret_arn=f"arn:aws:secretsmanager:us-east-1:123456789012:secret:{integration_id}",
        secret_version="v1",
        tags=[],
        status=IntegrationStatus.ACTIVE,
        owner="user-001",
        created_by="user-001",
        version=1,
        created_at=now,
        updated_at=now,
    )


def _make_audit(tenant_id: str, audit_id: str, integration_id: str):
    from integrations.domain.models import AuditAction, IntegrationAuditRecord

    now = datetime.now(tz=None)
    return IntegrationAuditRecord(
        tenant_id=tenant_id,
        audit_id=audit_id,
        integration_id=integration_id,
        action=AuditAction.INTEGRATION_CREATED,
        performed_by="user-001",
        result="success",
        timestamp=now,
        ttl=int(time.time()) + 180 * 86400,
    )


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTenantIsolation:
    """Tenant Isolation in Queries."""

    @settings(max_examples=30, deadline=10000)
    @given(
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
        name=integration_name_strategy,
    )
    def test_list_integrations_isolated_between_tenants(
        self, tenant_a: str, tenant_b: str, name: str
    ) -> None:
        """Listing integrations for tenant A never returns tenant B's records."""
        if tenant_a == tenant_b:
            return  # Skip when tenants are the same

        with mock_aws():
            _create_integrations_table()
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            table = dynamodb.Table(TABLE_NAME)

            from integrations.infra.repositories import IntegrationRepository

            repo = IntegrationRepository(table=table)

            # Create one integration per tenant
            repo.create(_make_integration(tenant_a, "int-a", name))
            repo.create(_make_integration(tenant_b, "int-b", name))

            # List for tenant A
            items_a, _ = repo.list_by_tenant(tenant_a)
            # List for tenant B
            items_b, _ = repo.list_by_tenant(tenant_b)

            # Tenant A sees only its own integration
            assert len(items_a) == 1
            assert items_a[0]["integration_id"] == "int-a"

            # Tenant B sees only its own integration
            assert len(items_b) == 1
            assert items_b[0]["integration_id"] == "int-b"

    @settings(max_examples=30, deadline=10000)
    @given(
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
    )
    def test_audit_logs_isolated_between_tenants(self, tenant_a: str, tenant_b: str) -> None:
        """Querying audit logs for tenant A never returns tenant B's records."""
        if tenant_a == tenant_b:
            return

        with mock_aws():
            _create_integrations_table()
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            table = dynamodb.Table(TABLE_NAME)

            from integrations.infra.repositories import IntegrationRepository

            repo = IntegrationRepository(table=table)

            # Create audit records for each tenant
            repo.create_audit_record(_make_audit(tenant_a, "aud-a", "int-a"))
            repo.create_audit_record(_make_audit(tenant_b, "aud-b", "int-b"))

            # Query tenant-wide audit via GSI3
            items_a, _ = repo.list_audit_records(tenant_a)
            items_b, _ = repo.list_audit_records(tenant_b)

            assert len(items_a) == 1
            assert items_a[0]["audit_id"] == "aud-a"

            assert len(items_b) == 1
            assert items_b[0]["audit_id"] == "aud-b"

    @settings(max_examples=30, deadline=10000)
    @given(
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
        name=integration_name_strategy,
    )
    def test_get_by_name_isolated_between_tenants(
        self, tenant_a: str, tenant_b: str, name: str
    ) -> None:
        """Resolving by name for tenant A never returns tenant B's integration."""
        if tenant_a == tenant_b:
            return

        with mock_aws():
            _create_integrations_table()
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            table = dynamodb.Table(TABLE_NAME)

            from integrations.infra.repositories import IntegrationRepository

            repo = IntegrationRepository(table=table)

            # Only tenant A has the integration
            repo.create(_make_integration(tenant_a, "int-a", name))

            # Tenant A can resolve it
            result_a = repo.get_by_name(tenant_a, name)
            assert result_a is not None
            assert result_a["integration_id"] == "int-a"

            # Tenant B cannot see it
            result_b = repo.get_by_name(tenant_b, name)
            assert result_b is None
