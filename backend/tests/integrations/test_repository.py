"""Unit tests for IntegrationRepository DynamoDB adapter.

Tests cover:
- create: PK/SK construction, GSI key population, duplicate guard
- get_by_id: table lookup, not-found
- get_by_name: GSI2 query, not-found
- list_by_tenant: GSI1 query, type filter, cursor pagination
- update: optimistic locking, version increment, conflict error
- soft_delete: sets status=deleted via update
- count_by_tenant: GSI1 COUNT query
- create_audit_record: PK/SK/GSI3 keys, TTL
- list_audit_records: per-integration (table PK) and tenant-wide (GSI3)

Requirements: 1.1, 2.1, 2.3, 2.4, 3.1, 3.2, 4.1, 9.1, 11.1, 11.2, 11.3,
              12.1, 12.3, 12.4, 12.5
"""

from __future__ import annotations

import time
from datetime import datetime

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE_NAME = "test-integrations"
TENANT_ID = "tenant-001"
TENANT_B = "tenant-002"


# ---------------------------------------------------------------------------
# Table creation helper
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


@pytest.fixture
def repo():
    """Create a moto-backed IntegrationRepository."""
    with mock_aws():
        _create_integrations_table()
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.Table(TABLE_NAME)

        from integrations.infra.repositories import IntegrationRepository

        yield IntegrationRepository(table=table)


# ---------------------------------------------------------------------------
# Test data helpers
# ---------------------------------------------------------------------------


def _make_integration(**overrides):
    """Build a minimal Integration domain model."""
    from integrations.domain.models import (
        AuthMethod,
        Integration,
        IntegrationStatus,
        IntegrationType,
    )

    now = datetime.now(tz=None)
    defaults = {
        "tenant_id": TENANT_ID,
        "integration_id": "int-abc123",
        "name": "my-openai",
        "display_name": "My OpenAI",
        "description": "OpenAI integration",
        "type": IntegrationType.INFERENCE_PROVIDER,
        "provider": "openai",
        "auth_method": AuthMethod.API_KEY,
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:test",
        "secret_version": "v1",
        "tags": ["ai", "llm"],
        "status": IntegrationStatus.ACTIVE,
        "owner": "user-001",
        "created_by": "user-001",
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    defaults.update(overrides)
    return Integration(**defaults)


def _make_audit(**overrides):
    """Build a minimal AuditRecord domain model."""
    from integrations.domain.models import AuditAction, IntegrationAuditRecord

    now = datetime.now(tz=None)
    defaults = {
        "tenant_id": TENANT_ID,
        "audit_id": "aud-001",
        "integration_id": "int-abc123",
        "action": AuditAction.INTEGRATION_CREATED,
        "performed_by": "user-001",
        "result": "success",
        "timestamp": now,
        "ttl": int(time.time()) + 180 * 86400,
    }
    defaults.update(overrides)
    return IntegrationAuditRecord(**defaults)


# ---------------------------------------------------------------------------
# Tests: create
# ---------------------------------------------------------------------------


class TestCreate:
    """Test integration record creation."""

    def test_creates_record_and_returns_integration(self, repo):
        integration = _make_integration()
        result = repo.create(integration)

        assert result.integration_id == "int-abc123"
        assert result.version == 1

    def test_record_retrievable_after_create(self, repo):
        integration = _make_integration()
        repo.create(integration)

        item = repo.get_by_id(TENANT_ID, "int-abc123")
        assert item is not None
        assert item["name"] == "my-openai"
        assert item["version"] == 1

    def test_gsi_keys_populated(self, repo):
        """GSI1, GSI2 keys are populated so queries work."""
        integration = _make_integration()
        repo.create(integration)

        # GSI2 lookup by name should work
        item = repo.get_by_name(TENANT_ID, "my-openai")
        assert item is not None
        assert item["integration_id"] == "int-abc123"

        # GSI1 listing should work
        items, _ = repo.list_by_tenant(TENANT_ID)
        assert len(items) == 1

    def test_duplicate_pk_raises_conflict(self, repo):
        """Creating the same integration ID twice raises an error."""
        from integrations.infra.repositories import IntegrationNameConflictError

        integration = _make_integration()
        repo.create(integration)

        with pytest.raises(IntegrationNameConflictError):
            repo.create(integration)


# ---------------------------------------------------------------------------
# Tests: get_by_id
# ---------------------------------------------------------------------------


class TestGetById:
    """Test primary key lookup."""

    def test_returns_item_when_exists(self, repo):
        repo.create(_make_integration())
        item = repo.get_by_id(TENANT_ID, "int-abc123")
        assert item is not None
        assert item["name"] == "my-openai"

    def test_returns_none_when_not_found(self, repo):
        item = repo.get_by_id(TENANT_ID, "nonexistent")
        assert item is None

    def test_strips_dynamodb_key_attributes(self, repo):
        repo.create(_make_integration())
        item = repo.get_by_id(TENANT_ID, "int-abc123")
        for key in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK"):
            assert key not in item


# ---------------------------------------------------------------------------
# Tests: get_by_name
# ---------------------------------------------------------------------------


class TestGetByName:
    """Test GSI2 name resolution."""

    def test_resolves_by_name(self, repo):
        repo.create(_make_integration())
        item = repo.get_by_name(TENANT_ID, "my-openai")
        assert item is not None
        assert item["integration_id"] == "int-abc123"

    def test_returns_none_when_name_not_found(self, repo):
        item = repo.get_by_name(TENANT_ID, "nonexistent")
        assert item is None

    def test_tenant_isolation(self, repo):
        """Name lookup for tenant B returns None when only tenant A has the record."""
        repo.create(_make_integration())
        item = repo.get_by_name(TENANT_B, "my-openai")
        assert item is None


# ---------------------------------------------------------------------------
# Tests: list_by_tenant
# ---------------------------------------------------------------------------


class TestListByTenant:
    """Test GSI1 listing with optional type filter and pagination."""

    def test_lists_all_integrations(self, repo):
        from integrations.domain.models import IntegrationType

        repo.create(_make_integration(integration_id="int-1", name="alpha"))
        repo.create(
            _make_integration(
                integration_id="int-2",
                name="beta",
                type=IntegrationType.SEARCH_PROVIDER,
            )
        )

        items, cursor = repo.list_by_tenant(TENANT_ID)
        assert len(items) == 2
        assert cursor is None

    def test_type_filter(self, repo):
        from integrations.domain.models import IntegrationType

        repo.create(_make_integration(integration_id="int-1", name="alpha"))
        repo.create(
            _make_integration(
                integration_id="int-2",
                name="beta",
                type=IntegrationType.SEARCH_PROVIDER,
            )
        )

        items, _ = repo.list_by_tenant(TENANT_ID, type_filter="inference_provider")
        assert len(items) == 1
        assert items[0]["name"] == "alpha"

    def test_pagination(self, repo):
        for i in range(5):
            repo.create(_make_integration(integration_id=f"int-{i}", name=f"int-{i}"))

        # First page
        items1, cursor1 = repo.list_by_tenant(TENANT_ID, limit=2)
        assert len(items1) == 2
        assert cursor1 is not None

        # Second page
        items2, cursor2 = repo.list_by_tenant(TENANT_ID, limit=2, cursor=cursor1)
        assert len(items2) == 2
        assert cursor2 is not None

        # Third page
        items3, cursor3 = repo.list_by_tenant(TENANT_ID, limit=2, cursor=cursor2)
        assert len(items3) == 1
        assert cursor3 is None

        # All items accounted for
        all_ids = {it["integration_id"] for it in items1 + items2 + items3}
        assert len(all_ids) == 5

    def test_tenant_isolation(self, repo):
        repo.create(_make_integration(tenant_id=TENANT_ID, integration_id="int-a", name="a"))
        repo.create(_make_integration(tenant_id=TENANT_B, integration_id="int-b", name="b"))

        items_a, _ = repo.list_by_tenant(TENANT_ID)
        items_b, _ = repo.list_by_tenant(TENANT_B)

        assert len(items_a) == 1
        assert items_a[0]["integration_id"] == "int-a"
        assert len(items_b) == 1
        assert items_b[0]["integration_id"] == "int-b"


# ---------------------------------------------------------------------------
# Tests: update
# ---------------------------------------------------------------------------


class TestUpdate:
    """Test optimistic locking update."""

    def test_updates_field_and_increments_version(self, repo):
        repo.create(_make_integration())

        result = repo.update(
            TENANT_ID,
            "int-abc123",
            updates={"description": "Updated description"},
            expected_version=1,
        )

        assert result["description"] == "Updated description"
        assert result["version"] == 2

    def test_version_mismatch_raises_conflict(self, repo):
        from integrations.infra.repositories import ConflictError

        repo.create(_make_integration())

        with pytest.raises(ConflictError):
            repo.update(
                TENANT_ID,
                "int-abc123",
                updates={"description": "stale update"},
                expected_version=99,
            )

    def test_sequential_updates_increment_version(self, repo):
        repo.create(_make_integration())

        repo.update(TENANT_ID, "int-abc123", {"description": "v2"}, expected_version=1)
        result = repo.update(TENANT_ID, "int-abc123", {"description": "v3"}, expected_version=2)

        assert result["version"] == 3


# ---------------------------------------------------------------------------
# Tests: soft_delete
# ---------------------------------------------------------------------------


class TestSoftDelete:
    """Test soft deletion."""

    def test_sets_status_to_deleted(self, repo):
        repo.create(_make_integration())
        repo.soft_delete(TENANT_ID, "int-abc123", expected_version=1)

        item = repo.get_by_id(TENANT_ID, "int-abc123")
        assert item["status"] == "deleted"
        assert item["version"] == 2

    def test_version_mismatch_raises_conflict(self, repo):
        from integrations.infra.repositories import ConflictError

        repo.create(_make_integration())

        with pytest.raises(ConflictError):
            repo.soft_delete(TENANT_ID, "int-abc123", expected_version=99)


# ---------------------------------------------------------------------------
# Tests: count_by_tenant
# ---------------------------------------------------------------------------


class TestCountByTenant:
    """Test GSI1 COUNT query for limit checking."""

    def test_returns_zero_for_empty_tenant(self, repo):
        assert repo.count_by_tenant(TENANT_ID) == 0

    def test_counts_integrations(self, repo):
        for i in range(3):
            repo.create(_make_integration(integration_id=f"int-{i}", name=f"name-{i}"))

        assert repo.count_by_tenant(TENANT_ID) == 3

    def test_counts_only_for_specified_tenant(self, repo):
        repo.create(_make_integration(tenant_id=TENANT_ID, integration_id="int-a", name="a"))
        repo.create(_make_integration(tenant_id=TENANT_B, integration_id="int-b", name="b"))

        assert repo.count_by_tenant(TENANT_ID) == 1
        assert repo.count_by_tenant(TENANT_B) == 1


# ---------------------------------------------------------------------------
# Tests: create_audit_record
# ---------------------------------------------------------------------------


class TestCreateAuditRecord:
    """Test audit record creation with TTL and GSI3 keys."""

    def test_creates_audit_record(self, repo):
        audit = _make_audit()
        repo.create_audit_record(audit)

        items, _ = repo.list_audit_records(TENANT_ID, integration_id="int-abc123")
        assert len(items) == 1
        assert items[0]["audit_id"] == "aud-001"
        assert items[0]["action"] == "integration_created"

    def test_ttl_is_set(self, repo):
        audit = _make_audit()
        repo.create_audit_record(audit)

        items, _ = repo.list_audit_records(TENANT_ID, integration_id="int-abc123")
        ttl = items[0]["ttl"]
        # TTL should be approximately 180 days from now
        expected_min = int(time.time()) + (179 * 86400)
        expected_max = int(time.time()) + (181 * 86400)
        assert expected_min <= ttl <= expected_max


# ---------------------------------------------------------------------------
# Tests: list_audit_records
# ---------------------------------------------------------------------------


class TestListAuditRecords:
    """Test audit log queries."""

    def test_per_integration_query(self, repo):
        """Queries table PK for a specific integration's audit records."""
        repo.create_audit_record(_make_audit(audit_id="aud-1"))
        repo.create_audit_record(_make_audit(audit_id="aud-2"))
        repo.create_audit_record(_make_audit(audit_id="aud-3", integration_id="int-other"))

        items, _ = repo.list_audit_records(TENANT_ID, integration_id="int-abc123")
        assert len(items) == 2
        audit_ids = {it["audit_id"] for it in items}
        assert audit_ids == {"aud-1", "aud-2"}

    def test_tenant_wide_query_via_gsi3(self, repo):
        """Queries GSI3 for all tenant audit records."""
        repo.create_audit_record(_make_audit(audit_id="aud-1"))
        repo.create_audit_record(_make_audit(audit_id="aud-2", integration_id="int-other"))

        items, _ = repo.list_audit_records(TENANT_ID)
        assert len(items) == 2

    def test_tenant_isolation_in_audit(self, repo):
        """Audit records for tenant A are not visible to tenant B."""
        repo.create_audit_record(_make_audit(tenant_id=TENANT_ID, audit_id="aud-a"))
        repo.create_audit_record(_make_audit(tenant_id=TENANT_B, audit_id="aud-b"))

        items_a, _ = repo.list_audit_records(TENANT_ID)
        items_b, _ = repo.list_audit_records(TENANT_B)

        assert len(items_a) == 1
        assert items_a[0]["audit_id"] == "aud-a"
        assert len(items_b) == 1
        assert items_b[0]["audit_id"] == "aud-b"

    def test_audit_pagination(self, repo):
        for i in range(5):
            repo.create_audit_record(_make_audit(audit_id=f"aud-{i}"))

        items1, cursor1 = repo.list_audit_records(TENANT_ID, integration_id="int-abc123", limit=2)
        assert len(items1) == 2
        assert cursor1 is not None

        items2, cursor2 = repo.list_audit_records(
            TENANT_ID, integration_id="int-abc123", limit=2, cursor=cursor1
        )
        assert len(items2) == 2

        items3, _ = repo.list_audit_records(
            TENANT_ID, integration_id="int-abc123", limit=2, cursor=cursor2
        )
        assert len(items3) == 1

        all_ids = {it["audit_id"] for it in items1 + items2 + items3}
        assert len(all_ids) == 5
