"""Prefix erasure of one tenant's rows: scope, paging, checkpoint and resume."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities import tenant_erasure as te

REGION = "us-east-1"


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        t = ddb.create_table(
            TableName="rows",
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
        yield t


def _put(table, pk: str, sk: str = "META") -> None:
    table.put_item(Item={"PK": pk, "SK": sk, "payload": "x"})


def _keys(table) -> set[tuple[str, str]]:
    out, kwargs = set(), {}
    while True:
        page = table.scan(**kwargs)
        out |= {(i["PK"], i["SK"]) for i in page["Items"]}
        if not page.get("LastEvaluatedKey"):
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def test_erases_every_partition_of_the_tenant_and_nothing_else(table) -> None:
    for i in range(30):
        _put(table, f"TENANT#t-1#ASSET#a{i}", "META#CORE")
        _put(table, f"TENANT#t-1#ASSET#a{i}", "REP#1")
    _put(table, "TENANT#t-1", "RESOURCE#x")
    _put(table, "TENANT#t-1#USER#u", "NOTIF#1")
    # Neighbours: a tenant whose id starts with the same letters, another tenant, a platform row.
    _put(table, "TENANT#t-10#ASSET#a", "META#CORE")
    _put(table, "TENANT#t-2#ASSET#a", "META#CORE")
    _put(table, "TENANT#PLATFORM", "RESOURCE#y")
    _put(table, "GLOBAL#config", "X")

    result = te.erase_tenant_rows(table, "t-1", page_limit=7)

    assert result.complete is True
    assert result.deleted == 62
    assert result.total_deleted == 62
    assert result.pages > 1
    assert _keys(table) == {
        ("TENANT#t-10#ASSET#a", "META#CORE"),
        ("TENANT#t-2#ASSET#a", "META#CORE"),
        ("TENANT#PLATFORM", "RESOURCE#y"),
        ("GLOBAL#config", "X"),
    }


def test_a_second_run_is_a_harmless_no_op(table) -> None:
    _put(table, "TENANT#t-1#ASSET#a")
    assert te.erase_tenant_rows(table, "t-1").deleted == 1
    again = te.erase_tenant_rows(table, "t-1")
    assert again.complete is True and again.deleted == 0


def test_runs_out_of_time_then_resumes_from_the_checkpoint(table) -> None:
    for i in range(40):
        _put(table, f"TENANT#t-1#ASSET#a{i:02d}")
    _put(table, "TENANT#t-9#ASSET#keep")

    # One page per call: the clock reads "no time left" from the second page on.
    first = te.erase_tenant_rows(table, "t-1", time_left=lambda: 0.0, page_limit=10)
    assert first.complete is False
    assert first.pages == 1
    checkpoint = table.get_item(Key={"PK": "TENANTERASURE#t-1", "SK": "SCAN"}).get("Item")
    assert checkpoint and checkpoint["last_key"]

    total = first.deleted
    for _ in range(10):
        step = te.erase_tenant_rows(table, "t-1", time_left=lambda: 0.0, page_limit=10)
        total += step.deleted
        if step.complete:
            break
    assert step.complete is True
    assert total == 40
    assert step.total_deleted == 40
    assert _keys(table) == {("TENANT#t-9#ASSET#keep", "META")}  # checkpoint removed too


def test_resume_starts_after_the_saved_position_not_the_beginning(table) -> None:
    for i in range(6):
        _put(table, f"TENANT#t-1#ASSET#a{i}")
    first = te.erase_tenant_rows(table, "t-1", time_left=lambda: 0.0, page_limit=3)
    assert first.complete is False
    calls: list[dict] = []
    real_scan = table.scan

    def spy(**kwargs):
        calls.append(kwargs)
        return real_scan(**kwargs)

    table.scan = spy  # type: ignore[method-assign]
    te.erase_tenant_rows(table, "t-1", page_limit=3)
    assert "ExclusiveStartKey" in calls[0]


@pytest.mark.parametrize("bad", ["", "a#b"])
def test_refuses_a_tenant_id_that_would_widen_the_prefix(table, bad: str) -> None:
    _put(table, "TENANT#t-1#ASSET#a")
    with pytest.raises(ValueError):
        te.erase_tenant_rows(table, bad)
    assert _keys(table) == {("TENANT#t-1#ASSET#a", "META")}


def test_requeue_sends_the_body_and_fails_loudly_without_a_queue() -> None:
    sent: list[dict] = []

    class _Sqs:
        def send_message(self, **kwargs):
            sent.append(kwargs)

    platform = {"tenant_id": {"StringValue": "PLATFORM", "DataType": "String"}}
    te.requeue_message("https://sqs/q", "{}", client=_Sqs())
    assert sent == [
        {"QueueUrl": "https://sqs/q", "MessageBody": "{}", "MessageAttributes": platform}
    ]
    with pytest.raises(RuntimeError):
        te.requeue_message("", "{}", client=_Sqs())
    # An erasure that waits on something running elsewhere holds the message back.
    sent.clear()
    te.requeue_message("https://sqs/q", "{}", client=_Sqs(), delay_seconds=60)
    assert sent == [
        {
            "QueueUrl": "https://sqs/q",
            "MessageBody": "{}",
            "MessageAttributes": platform,
            "DelaySeconds": 60,
        }
    ]


def test_requeue_stamps_the_tenant_being_erased() -> None:
    sent: list[dict] = []

    class _Sqs:
        def send_message(self, **kwargs):
            sent.append(kwargs)

    body = '{"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-9"}}'
    te.requeue_message("https://sqs/q", body, client=_Sqs())
    assert sent[0]["MessageAttributes"]["tenant_id"]["StringValue"] == "t-9"
    assert sent[0]["MessageBody"] == body


def test_publish_ack_raises_when_the_bus_does_not_accept_the_event() -> None:
    class Ack:
        tenant_id = "t1"
        domain = "x"

    te.publish_ack(Ack(), publish=lambda _e: "evt-1")
    with pytest.raises(te.AckNotPublishedError):
        te.publish_ack(Ack(), publish=lambda _e: None)
