"""Property-based tests for audit record TTL.

**Audit Record TTL** — For any audit record, TTL is set to
epoch timestamp approximately 180 days from creation (within 1-day tolerance).

"""

from __future__ import annotations

import time
from datetime import datetime
from decimal import Decimal

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import AuditAction, IntegrationAuditRecord
from integrations.infra.repositories import AUDIT_TTL_DAYS

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE_NAME = "test-integrations"

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

safe_text = st.text(
    min_size=1,
    max_size=50,
    alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
).filter(lambda s: len(s.strip()) > 0)

audit_action_strategy = st.sampled_from(list(AuditAction))
result_strategy = st.sampled_from(["success", "failure"])

# 180 days in seconds
TTL_180_DAYS = AUDIT_TTL_DAYS * 24 * 60 * 60
# 1-day tolerance in seconds
ONE_DAY_TOLERANCE = 86400


# ---------------------------------------------------------------------------
# Table creation helper
# ---------------------------------------------------------------------------


def _create_table_and_repo():
    """Create the integrations DynamoDB table and return a repository."""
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

    table = dynamodb.Table(TABLE_NAME)

    from integrations.infra.repositories import IntegrationRepository

    return IntegrationRepository(table=table)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env_vars(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("INTEGRATIONS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test")


@pytest.fixture()
def moto_repo():
    """Create a moto-backed IntegrationRepository (shared across examples)."""
    with mock_aws():
        yield _create_table_and_repo()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_audit(
    tenant_id: str = "tenant-001",
    integration_id: str = "int-001",
    audit_id: str = "aud-001",
    action: AuditAction = AuditAction.INTEGRATION_CREATED,
    performed_by: str = "user-001",
    result: str = "success",
) -> IntegrationAuditRecord:
    return IntegrationAuditRecord(
        tenant_id=tenant_id,
        audit_id=audit_id,
        integration_id=integration_id,
        action=action,
        performed_by=performed_by,
        result=result,
        timestamp=datetime.now(tz=None),
        ttl=0,  # Will be overwritten by create_audit_record
    )


# ---------------------------------------------------------------------------
# Property Tests — TTL computation properties (no DynamoDB needed)
# ---------------------------------------------------------------------------


class TestAuditRecordTTL:
    """Audit Record TTL."""

    def test_audit_ttl_days_constant_is_180(self) -> None:
        """The AUDIT_TTL_DAYS constant is 180."""
        assert AUDIT_TTL_DAYS == 180

    @settings(max_examples=20, deadline=None)
    @given(
        tenant_id=safe_text,
        integration_id=safe_text,
        audit_id=safe_text,
        action=audit_action_strategy,
        performed_by=safe_text,
        result=result_strategy,
    )
    def test_ttl_approximately_180_days_from_now(
        self,
        tenant_id: str,
        integration_id: str,
        audit_id: str,
        action: AuditAction,
        performed_by: str,
        result: str,
    ) -> None:
        """For any audit record, the stored TTL is approximately 180 days from
        the current time (within 1-day tolerance).

        """
        with mock_aws():
            repo = _create_table_and_repo()
            audit = _make_audit(
                tenant_id=tenant_id,
                integration_id=integration_id,
                audit_id=audit_id,
                action=action,
                performed_by=performed_by,
                result=result,
            )

            time_before = int(time.time())
            repo.create_audit_record(audit)
            time_after = int(time.time())

            items, _ = repo.list_audit_records(tenant_id, integration_id=integration_id)
            assert len(items) >= 1

            stored_ttl = int(items[0]["ttl"])

            expected_min = time_before + TTL_180_DAYS - ONE_DAY_TOLERANCE
            expected_max = time_after + TTL_180_DAYS + ONE_DAY_TOLERANCE
            assert expected_min <= stored_ttl <= expected_max, (
                f"TTL {stored_ttl} not within tolerance: expected [{expected_min}, {expected_max}]"
            )

    @settings(max_examples=20, deadline=None)
    @given(
        tenant_id=safe_text,
        integration_id=safe_text,
        audit_id=safe_text,
        action=audit_action_strategy,
        performed_by=safe_text,
        result=result_strategy,
    )
    def test_ttl_is_positive_integer(
        self,
        tenant_id: str,
        integration_id: str,
        audit_id: str,
        action: AuditAction,
        performed_by: str,
        result: str,
    ) -> None:
        """For any audit record, the TTL is always a positive integer."""
        with mock_aws():
            repo = _create_table_and_repo()
            audit = _make_audit(
                tenant_id=tenant_id,
                integration_id=integration_id,
                audit_id=audit_id,
                action=action,
                performed_by=performed_by,
                result=result,
            )
            repo.create_audit_record(audit)

            items, _ = repo.list_audit_records(tenant_id, integration_id=integration_id)
            assert len(items) >= 1

            stored_ttl = items[0]["ttl"]
            assert isinstance(stored_ttl, int | float | Decimal)
            assert int(stored_ttl) > 0

    @settings(max_examples=20, deadline=None)
    @given(
        tenant_id=safe_text,
        integration_id=safe_text,
        audit_id=safe_text,
        action=audit_action_strategy,
        performed_by=safe_text,
        result=result_strategy,
    )
    def test_ttl_is_in_the_future(
        self,
        tenant_id: str,
        integration_id: str,
        audit_id: str,
        action: AuditAction,
        performed_by: str,
        result: str,
    ) -> None:
        """For any audit record, the TTL is always in the future (greater than
        current time).

        """
        with mock_aws():
            repo = _create_table_and_repo()
            audit = _make_audit(
                tenant_id=tenant_id,
                integration_id=integration_id,
                audit_id=audit_id,
                action=action,
                performed_by=performed_by,
                result=result,
            )
            repo.create_audit_record(audit)

            items, _ = repo.list_audit_records(tenant_id, integration_id=integration_id)
            assert len(items) >= 1

            stored_ttl = int(items[0]["ttl"])
            current_time = int(time.time())
            assert stored_ttl > current_time, (
                f"TTL {stored_ttl} is not in the future (current: {current_time})"
            )
