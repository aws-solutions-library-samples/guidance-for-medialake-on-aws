"""The audit write accepts every JSON number an EventBridge payload can carry.

boto3's DynamoDB resource refuses a Python ``float`` anywhere in an item, and a parsed
EventBridge ``detail`` carries one whenever a publisher emits a fractional number
(``NodeRunCompleted.duration_ms``, scores, costs). The whole write failed with
``TypeError: Float types are not supported``, the record dead-lettered, and the event
never reached the audit table. Run against moto's DynamoDB so the real serializer
decides, not a mock.
"""

from __future__ import annotations

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

import audit.workers.index_audit_events.repositories as repo
from audit.workers.index_audit_events.models import IntegrationAuditRecord

TABLE = "test-audit-table"


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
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
        monkeypatch.setattr(repo, "_dynamodb", resource)
        monkeypatch.setattr(repo, "_table_name", TABLE)
        yield resource.Table(TABLE)


def _record(detail: dict) -> IntegrationAuditRecord:
    return IntegrationAuditRecord(
        event_id="evt-1",
        tenant_id="default",
        source="media-lake.pipelines",
        detail_type="NodeRunCompleted",
        detail=detail,
        timestamp="2026-09-27T18:00:00Z",
        expires_at=1_800_000_000,
    )


def test_a_float_anywhere_in_the_detail_is_written(table) -> None:
    detail = {
        "tenant_id": "default",
        "duration_ms": 1234.5,
        "metrics": [{"score": 0.1}, {"score": 2.0}],
        "nested": {"cost": {"usd": 0.000123}},
    }
    repo.put_audit_record(_record(detail))

    item = table.get_item(Key={"PK": "TENANT#default", "SK": "AUDIT#evt-1"})["Item"]
    # The float's decimal rendering, not its binary expansion (Decimal(0.1) would be
    # 0.1000000000000000055511151231257827...).
    assert item["detail"]["duration_ms"] == Decimal("1234.5")
    assert item["detail"]["metrics"][0]["score"] == Decimal("0.1")
    assert item["detail"]["nested"]["cost"]["usd"] == Decimal("0.000123")


def test_the_record_reads_back_through_the_same_repository(table) -> None:
    repo.put_audit_record(_record({"tenant_id": "default", "duration_ms": 12.25}))
    got = repo.get_audit_record("default", "evt-1")
    assert got is not None and got.detail["duration_ms"] == Decimal("12.25")


def test_a_duplicate_is_still_idempotent(table) -> None:
    repo.put_audit_record(_record({"tenant_id": "default", "duration_ms": 1.5}))
    repo.put_audit_record(_record({"tenant_id": "default", "duration_ms": 9.5}))
    item = table.get_item(Key={"PK": "TENANT#default", "SK": "AUDIT#evt-1"})["Item"]
    assert item["detail"]["duration_ms"] == Decimal("1.5")
