"""Permissions tenant erasure: the tenant's rows go, a neighbour whose id starts the same stays."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

REGION = "us-east-1"
TABLE = "permissions"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PERMISSIONS_TABLE_NAME", TABLE)
    monkeypatch.setenv("ERASURE_QUEUE_URL", "https://sqs.example/permissions-erasure")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "permissions")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "permissions")


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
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


def _context(seconds: float = 300.0) -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "permissions-tenant-erasure"
    ctx.aws_request_id = "req"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:111122223333:function:f"
    ctx.get_remaining_time_in_millis.return_value = int(seconds * 1000)
    return ctx


def _event(tenant: str, detail_type: str = "TenantDeletionRequested") -> dict:
    envelope = {
        "detail-type": detail_type,
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant, "erasure_contract_version": "1"},
    }
    return {"Records": [{"messageId": "m-1", "body": json.dumps(envelope)}]}


def _seed(table) -> None:
    for tenant in ("t-1", "t-10"):
        for pk, sk in [
            ("TENANT#{t}#PS#ps1", "METADATA"),
            ("TENANT#{t}#PS#ps2", "METADATA"),
            ("TENANT#{t}#TEAM#admins", "PS_ASSIGNMENT#ps1"),
            ("TENANT#{t}#TEAM#admins", "RESOLVED_PERMISSIONS"),
            ("TENANT#{t}#ROLE#admin", "PS_ASSIGNMENT#ps1"),
        ]:
            table.put_item(Item={"PK": pk.format(t=tenant), "SK": sk})


def _pks(table) -> set[str]:
    return {i["PK"] for i in table.scan()["Items"]}


def _is_t1(pk: str) -> bool:
    return pk == "TENANT#t-1" or pk.startswith("TENANT#t-1#")


def test_erases_the_tenants_rows_and_acks(table, acks) -> None:
    from workers.tenant_erasure.handler import handler

    _seed(table)
    assert handler(_event("t-1"), _context()) == {"batchItemFailures": []}

    assert not any(_is_t1(pk) for pk in _pks(table))
    assert any(pk.startswith("TENANT#t-10") for pk in _pks(table))
    (ack,) = acks
    assert (ack.domain, ack.tenant_id, ack.items_deleted) == ("permissions", "t-1", 5)
    assert (ack.source, ack.detail_type) == ("media-lake.permissions", "TenantDataErased")


def test_the_default_tenant_and_other_events_erase_nothing(table, acks) -> None:
    from workers.tenant_erasure.handler import handler

    _seed(table)
    before = _pks(table)
    handler(_event("default"), _context())
    handler(_event("t-1", "TenantCreated"), _context())
    assert _pks(table) == before and acks == []


def test_a_bus_that_rejects_the_ack_fails_the_record(table, monkeypatch) -> None:
    from workers.tenant_erasure.handler import handler

    _seed(table)
    monkeypatch.setattr("shared_utilities.events.publish_event", lambda *_a, **_k: None)
    result = handler(_event("t-1"), _context())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_out_of_time_continues_on_a_fresh_message(table, acks, monkeypatch) -> None:
    from workers.tenant_erasure.handler import handler

    from shared_utilities import tenant_erasure

    _seed(table)
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **_k: queued.append((url, body))
    )
    real = tenant_erasure.erase_tenant_rows
    # One row per page: the first call stops after a page because no time is left.
    monkeypatch.setattr(
        tenant_erasure, "erase_tenant_rows", lambda *a, **k: real(*a, **{**k, "page_limit": 1})
    )
    handler(_event("t-1"), _context(seconds=10.0))
    assert acks == [] and len(queued) == 1

    handler({"Records": [{"messageId": "m-2", "body": queued[0][1]}]}, _context())
    assert len(acks) == 1 and not any(_is_t1(pk) for pk in _pks(table))
