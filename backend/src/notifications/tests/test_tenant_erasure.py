"""Notifications tenant erasure: a deleted tenant's rows go, its neighbours' stay, and it acks."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from shared_utilities import tenant_erasure  # noqa: E402

import tenant_erasure_handler as worker  # noqa: E402

TABLE = "test-notifications"


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_TABLE_NAME", TABLE)
    monkeypatch.setenv("ERASURE_QUEUE_URL", "https://sqs.example/erasure")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        yield ddb.create_table(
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


@pytest.fixture
def acks(monkeypatch):
    sent: list = []
    monkeypatch.setattr(
        "shared_utilities.events.publish_event", lambda e, **_k: sent.append(e) or "id"
    )
    return sent


def _context(seconds: float = 300.0):
    return SimpleNamespace(
        get_remaining_time_in_millis=lambda: int(seconds * 1000),
        function_name="notification-tenant-erasure",
        aws_request_id="req",
        invoked_function_arn="arn:aws:lambda:us-east-1:111122223333:function:f",
        memory_limit_in_mb=256,
    )


def _event(tenant: str, *, detail_type: str = "TenantDeletionRequested") -> dict:
    envelope = {
        "detail-type": detail_type,
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant, "erasure_contract_version": "1"},
    }
    return {"Records": [{"messageId": "m-1", "body": json.dumps(envelope)}]}


def _seed(table) -> None:
    for tenant in ("t-1", "t-10", "t-2"):
        for user in ("u1", "u2"):
            pk = f"TENANT#{tenant}#USER#{user}"
            table.put_item(Item={"PK": pk, "SK": "NOTIF#2026#n1", "tenant_id": tenant})
            table.put_item(Item={"PK": pk, "SK": "CLAIM#n1"})
            table.put_item(Item={"PK": pk, "SK": "PREF#notifications"})
    table.put_item(Item={"PK": "TENANT#t-1#USER#u1", "SK": "SUB#pipeline"})


def _remaining(table) -> set[str]:
    """Partitions that still hold a row (queried by key: the fixtures use known users)."""
    from boto3.dynamodb.conditions import Key

    users = ["u1", "u2", *(f"u{i}" for i in range(30))]
    pks = [f"TENANT#{t}#USER#{u}" for t in ("t-1", "t-10", "t-2") for u in users]
    return {
        pk for pk in pks if table.query(KeyConditionExpression=Key("PK").eq(pk), Limit=1)["Items"]
    }


def test_erases_every_row_kind_of_the_tenant_and_acks(table, acks) -> None:
    _seed(table)

    result = worker.handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": []}
    remaining = _remaining(table)
    assert not any(pk.startswith("TENANT#t-1#") for pk in remaining)
    # Neighbours, including a tenant whose id merely starts the same way, are untouched.
    assert "TENANT#t-10#USER#u1" in remaining and "TENANT#t-2#USER#u2" in remaining
    assert len(acks) == 1
    ack = acks[0]
    assert ack.domain == "notifications"
    assert ack.tenant_id == "t-1"
    assert ack.items_deleted == 7
    assert ack.erasure_contract_version == "1"
    assert (ack.source, ack.detail_type) == ("media-lake.notifications", "TenantDataErased")


def test_redelivery_after_completion_is_harmless_and_acks_again(table, acks) -> None:
    _seed(table)
    worker.handler(_event("t-1"), _context())
    again = worker.handler(_event("t-1"), _context())
    assert again == {"batchItemFailures": []}
    assert [a.items_deleted for a in acks] == [7, 0]


def test_default_tenant_and_other_events_erase_nothing(table, acks) -> None:
    _seed(table)
    before = _remaining(table)
    worker.handler(_event("default"), _context())
    worker.handler(_event("t-1", detail_type="MemberRemoved"), _context())
    assert _remaining(table) == before
    assert acks == []


def test_a_bus_that_rejects_the_ack_fails_the_record(table, monkeypatch) -> None:
    _seed(table)
    monkeypatch.setattr("shared_utilities.events.publish_event", lambda *_a, **_k: None)
    result = worker.handler(_event("t-1"), _context())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_malformed_records_are_dropped_not_retried(table, acks) -> None:
    result = worker.handler({"Records": [{"messageId": "m-9", "body": "not json"}]}, _context())
    assert result == {"batchItemFailures": []}
    assert acks == []


def test_out_of_time_saves_position_and_continues_on_a_fresh_message(
    table, acks, monkeypatch
) -> None:
    for i in range(30):
        table.put_item(Item={"PK": f"TENANT#t-1#USER#u{i}", "SK": "NOTIF#1"})
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **_k: queued.append((url, body))
    )
    real = tenant_erasure.erase_tenant_rows
    monkeypatch.setattr(
        tenant_erasure,
        "erase_tenant_rows",
        lambda t, tid, **kw: real(t, tid, page_limit=10, **kw),
    )

    result = worker.handler(_event("t-1"), _context(seconds=1.0))

    assert result == {"batchItemFailures": []}
    assert acks == []  # not acknowledged until every row is gone
    assert len(queued) == 1 and queued[0][0] == "https://sqs.example/erasure"
    assert json.loads(queued[0][1])["detail"]["tenant_id"] == "t-1"
    assert table.get_item(Key={"PK": "TENANTERASURE#t-1", "SK": "SCAN"}).get("Item")

    # The continuation, with time, finishes and acks the whole count.
    worker.handler({"Records": [{"messageId": "m-2", "body": queued[0][1]}]}, _context())
    assert acks and acks[0].items_deleted == 30
    assert not _remaining(table)


def test_a_failed_requeue_fails_the_record(table, acks, monkeypatch) -> None:
    for i in range(30):
        table.put_item(Item={"PK": f"TENANT#t-1#USER#u{i}", "SK": "NOTIF#1"})
    real = tenant_erasure.erase_tenant_rows
    monkeypatch.setattr(
        tenant_erasure, "erase_tenant_rows", lambda t, tid, **kw: real(t, tid, page_limit=10, **kw)
    )
    boom = MagicMock(side_effect=RuntimeError("sqs down"))
    monkeypatch.setattr(tenant_erasure, "requeue_message", boom)
    result = worker.handler(_event("t-1"), _context(seconds=1.0))
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
