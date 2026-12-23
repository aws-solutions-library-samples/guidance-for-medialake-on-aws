"""The Me erasure worker removes a person's preferences when they or their access go.

Driven against moto with the real handler module.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

TABLE = "test-me-erasure"
_HANDLER = Path(__file__).resolve().parents[2] / "src/me/workers/erase_user_data/handler.py"


def _table():
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(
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


_FAMILIES = (
    "SETTINGS",
    "FAV#999#asset#a-1",
    "FAVKEY#asset#a-1",
    "RECENT#ASSET#a-1",
    "SPACEPREF#agents#tabs",
    "SPACEPREF#shell#last-space",
)


def _seed(table, pk: str) -> None:
    for sk in _FAMILIES:
        table.put_item(Item={"PK": pk, "SK": sk})


def _pks(table) -> set[str]:
    return {item["PK"] for item in table.scan()["Items"]}


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setenv("ME_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        table = _table()
        spec = importlib.util.spec_from_file_location("me_erase_worker", _HANDLER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        published: list = []
        monkeypatch.setattr(module, "publish_event", lambda e: published.append(e) or "evt-1")
        yield module, table, published


def _run(module, detail_type: str, **detail):
    module.process({"detail-type": detail_type, "detail": detail})


def _sqs(*bodies) -> dict:
    return {
        "Records": [
            {"messageId": f"m-{n}", "body": body if isinstance(body, str) else json.dumps(body)}
            for n, body in enumerate(bodies)
        ]
    }


def test_tenant_deletion_erases_every_member_including_removed_ones(worker):
    module, table, published = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "TENANT#t-a#USER#u-removed-earlier")
    _seed(table, "TENANT#t-a2#USER#u-1")  # a tenant id sharing the prefix
    _seed(table, "TENANT#t-b#USER#u-1")
    _seed(table, "USER#u-1")  # the person's own settings

    _run(module, "TenantDeletionRequested", tenant_id="t-a", erasure_contract_version="2")

    assert _pks(table) == {"TENANT#t-a2#USER#u-1", "TENANT#t-b#USER#u-1", "USER#u-1"}
    (ack,) = published
    assert (ack.domain, ack.tenant_id, ack.records_deleted) == ("me", "t-a", 2 * len(_FAMILIES))
    assert ack.erasure_contract_version == "2"
    assert ack.source == "media-lake.me"


def test_the_default_tenant_is_never_erased(worker):
    module, table, published = worker
    _seed(table, "TENANT#default#USER#u-1")
    _run(module, "TenantDeletionRequested", tenant_id="default")
    assert _pks(table) == {"TENANT#default#USER#u-1"}
    assert published == []


def test_member_removal_erases_that_tenant_only(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "TENANT#t-b#USER#u-1")
    _seed(table, "USER#u-1")
    _run(module, "MemberRemoved", tenant_id="t-a", user_id="u-1")
    assert _pks(table) == {"TENANT#t-b#USER#u-1", "USER#u-1"}


def test_deleting_the_identity_erases_the_persons_own_settings(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "USER#u-1")
    _seed(table, "USER#u-2")
    _run(module, "UserDeleted", tenant_id="t-a", user_id="u-1", identity_deleted=True)
    assert _pks(table) == {"USER#u-2"}


def test_removing_only_a_tenants_rows_keeps_the_persons_settings(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "USER#u-1")
    _run(module, "UserDeleted", tenant_id="t-a", user_id="u-1", identity_deleted=False)
    assert _pks(table) == {"USER#u-1"}


def test_erasing_twice_is_harmless(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _run(module, "MemberRemoved", tenant_id="t-a", user_id="u-1")
    _run(module, "MemberRemoved", tenant_id="t-a", user_id="u-1")
    assert _pks(table) == set()


def test_a_large_partition_is_erased_across_pages(worker):
    module, table, _ = worker
    with table.batch_writer() as batch:
        for n in range(1200):
            batch.put_item(Item={"PK": "TENANT#t-a#USER#u-1", "SK": f"RECENT#ASSET#{n:05d}"})
    _run(module, "MemberRemoved", tenant_id="t-a", user_id="u-1")
    assert _pks(table) == set()


def test_a_failure_propagates_so_the_event_is_retried(worker, monkeypatch):
    module, _, published = worker
    monkeypatch.setenv("ME_TABLE_NAME", "")
    with pytest.raises(RuntimeError, match="ME_TABLE_NAME"):
        _run(module, "TenantDeletionRequested", tenant_id="t-a")
    assert published == []
    result = module.handler.__wrapped__(
        _sqs({"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-a"}}),
        MagicMock(),
    )
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-0"}]}


def test_a_queue_batch_reports_only_the_failed_record(worker, monkeypatch):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    real = module.delete_partition

    def flaky(tbl, pk):
        if pk.endswith("u-boom"):
            raise RuntimeError("throttled")
        return real(tbl, pk)

    monkeypatch.setattr(module, "delete_partition", flaky)
    removed = {"detail-type": "MemberRemoved", "detail": {"tenant_id": "t-a", "user_id": "u-1"}}
    boom = {"detail-type": "MemberRemoved", "detail": {"tenant_id": "t-a", "user_id": "u-boom"}}
    result = module.handler.__wrapped__(_sqs(removed, boom, "not json"), MagicMock())

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert _pks(table) == set()


def test_space_preferences_go_with_the_partition_and_other_peoples_stay(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "TENANT#t-a#USER#u-2")
    _seed(table, "TENANT#t-b#USER#u-1")
    _run(module, "UserDeleted", tenant_id="t-a", user_id="u-1", identity_deleted=False)
    left = {(i["PK"], i["SK"]) for i in table.scan()["Items"] if i["SK"].startswith("SPACEPREF#")}
    assert ("TENANT#t-a#USER#u-1", "SPACEPREF#agents#tabs") not in left
    assert ("TENANT#t-a#USER#u-1", "SPACEPREF#shell#last-space") not in left
    assert ("TENANT#t-a#USER#u-2", "SPACEPREF#agents#tabs") in left
    assert ("TENANT#t-b#USER#u-1", "SPACEPREF#shell#last-space") in left


def test_tenant_deletion_removes_every_members_space_preferences(worker):
    module, table, _ = worker
    _seed(table, "TENANT#t-a#USER#u-1")
    _seed(table, "TENANT#t-a#USER#u-2")
    _seed(table, "TENANT#t-b#USER#u-1")
    _run(module, "TenantDeletionRequested", tenant_id="t-a")
    assert {i["PK"] for i in table.scan()["Items"] if i["SK"].startswith("SPACEPREF#")} == {
        "TENANT#t-b#USER#u-1"
    }
