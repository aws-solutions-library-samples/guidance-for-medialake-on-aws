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
        repo.begin_batch()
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


def _put(detail_type, event_id, detail=None):
    record = _record(detail or {"tenant_id": "t-erasing"})
    record.tenant_id, record.event_id, record.detail_type = "t-erasing", event_id, detail_type
    return repo.put_audit_record(record)


def _rows(table):
    return table.query(
        KeyConditionExpression="PK = :p", ExpressionAttributeValues={":p": "TENANT#t-erasing"}
    )["Items"]


def test_before_the_marker_a_record_is_written_and_a_duplicate_is_ignored(table) -> None:
    assert _put("UserDeleted", "e1") is True
    assert _put("UserDeleted", "e1") is True
    assert len(_rows(table)) == 1


def test_after_the_marker_only_scrubbed_erasure_events_are_written(table) -> None:
    table.put_item(Item={"PK": "ERASURE#t-erasing", "SK": "STARTED"})
    assert _put("UserDeleted", "e1") is False
    assert _put("CollectionItemRemoved", "e2") is False
    assert _put(
        "TenantDeletionRequested", "e3", {"tenant_id": "t-erasing", "requested_by": "ann@x.io"}
    )
    (row,) = _rows(table)
    assert row["detail_type"] == "TenantDeletionRequested"
    assert row["detail"] == {"tenant_id": "t-erasing", "requested_by": ""}
    assert _put("TenantDeletionRequested", "e3") is True  # a redelivery is still idempotent
    assert len(_rows(table)) == 1


def test_the_marker_of_another_tenant_does_not_block(table) -> None:
    table.put_item(Item={"PK": "ERASURE#someone-else", "SK": "STARTED"})
    assert _put("UserDeleted", "e1") is True


def test_the_write_is_a_plain_put_with_one_consistent_marker_read_per_tenant_per_batch(
    table, monkeypatch
) -> None:
    """A transaction on the marker conflicted across concurrent writers (TransactionConflict)."""
    calls: list[tuple[str, dict]] = []
    real = repo._table

    class Spy:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            def call(**kw):
                calls.append((name, kw))
                return getattr(self._inner, name)(**kw)

            return call

    monkeypatch.setattr(repo, "_table", lambda: Spy(real()))
    monkeypatch.setattr(
        repo._dynamodb.meta.client,
        "transact_write_items",
        lambda **_kw: pytest.fail("the write must not be a transaction"),
    )
    assert _put("UserDeleted", "e1") and _put("UserDeleted", "e2")
    gets = [kw for name, kw in calls if name == "get_item"]
    assert len(gets) == 1 and gets[0]["ConsistentRead"] is True
    assert gets[0]["Key"] == {"PK": "ERASURE#t-erasing", "SK": "STARTED"}
    assert [name for name, _ in calls].count("put_item") == 2
    repo.begin_batch()
    _put("UserDeleted", "e3")
    assert len([1 for name, _ in calls if name == "get_item"]) == 2


def test_a_marker_written_mid_batch_is_seen_by_the_next_batch(table) -> None:
    assert _put("UserDeleted", "e1") is True
    table.put_item(Item={"PK": "ERASURE#t-erasing", "SK": "STARTED"})
    repo.begin_batch()
    assert _put("UserDeleted", "e2") is False
