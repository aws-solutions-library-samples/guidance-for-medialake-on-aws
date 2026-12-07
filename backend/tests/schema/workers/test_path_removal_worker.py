"""The path-removal recorder writes one row per removal, idempotently.

At-least-once delivery means the same ``PathRemovalRequested`` can arrive twice; the second
delivery must write nothing and succeed. A message without the identifiers the key needs is
refused (and so retried, then dead-lettered) rather than recorded under a partial key.

"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_SCHEMA_SRC = str(Path(__file__).resolve().parents[3] / "src" / "schema")
if _SCHEMA_SRC not in sys.path:
    sys.path.insert(0, _SCHEMA_SRC)

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_TABLE = "test-schema-path-removal"


def _detail(**overrides):
    detail = {
        "tenant_id": "t-acme",
        "profile_id": "prf-1",
        "mount_id": "mnt-1",
        "block_id": "blk-1",
        "major": 2,
        "profile_revision": 7,
        "removed_paths": [{"path": "editorial.dateline", "disposition": "removed"}],
        "reindex_required": False,
        "event_id": "evt-1",
    }
    detail.update(overrides)
    return detail


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("SCHEMA_TABLE_NAME", _TABLE)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        created = resource.create_table(
            TableName=_TABLE,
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
        import infra.record_repository as repository_module

        monkeypatch.setattr(repository_module, "_dynamodb", resource)
        yield created


def _handler():
    from workers.path_removal import handler

    return handler


def test_a_removal_is_recorded_under_the_owning_tenant(table):
    assert _handler().process_event("PathRemovalRequested", _detail()) is True
    items = table.scan()["Items"]
    assert len(items) == 1
    [item] = items
    assert item["PK"].endswith("t-acme")
    assert item["SK"] == "PATHREMOVAL#prf-1#mnt-1#7"
    assert item["removed_paths"] == [{"path": "editorial.dateline", "disposition": "removed"}]
    assert item["reindex_required"] is False


def test_a_redelivery_writes_nothing(table):
    handler = _handler()
    assert handler.process_event("PathRemovalRequested", _detail()) is True
    assert handler.process_event("PathRemovalRequested", _detail(event_id="evt-2")) is False
    assert len(table.scan()["Items"]) == 1


def test_a_second_removal_of_a_recreated_mount_is_a_second_record(table):
    handler = _handler()
    handler.process_event("PathRemovalRequested", _detail())
    handler.process_event("PathRemovalRequested", _detail(profile_revision=9))
    assert len(table.scan()["Items"]) == 2


@pytest.mark.parametrize("missing", ["tenant_id", "profile_id", "mount_id", "profile_revision"])
def test_a_message_without_its_key_is_refused(table, missing):
    detail = _detail()
    detail.pop(missing)
    with pytest.raises(_handler().MalformedPathRemovalEvent):
        _handler().process_event("PathRemovalRequested", detail)
    assert table.scan()["Items"] == []


def test_another_detail_type_is_ignored(table):
    assert _handler().process_event("BlockArchived", _detail()) is False
    assert table.scan()["Items"] == []


def test_the_sqs_wrapper_unwraps_the_eventbridge_envelope(table):
    class _Record:
        body = json.dumps({"detail-type": "PathRemovalRequested", "detail": _detail()})

    _handler().record_handler(_Record())
    assert len(table.scan()["Items"]) == 1
