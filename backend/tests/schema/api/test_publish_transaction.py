"""Publish is one transaction: the active version row and its outbox entry.

Driven through the route against moto with the real ``RecordRepository``, a schema table and
an outbox table, so what is asserted is what DynamoDB holds:

* a publish commits the version and exactly one ``BlockVersionPublished`` outbox row in ONE
  ``TransactWriteItems``, and answers ``200``;
* a refused ``PutEvents`` leaves that row for the relay and still answers ``200``;
* an accepted publish clears the row;
* a lost race (the block moved since the route read it) writes neither the version nor the row;
* an unmappable major is a ``422`` and writes nothing at all.

The repository half (status updates, re-announcements) is pinned by
``tests/schema/infra/test_record_repository_outbox.py``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from api.app import app
from domain.records import Block, BlockFieldReference, BlockVersion, Capability, Field
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.record_repository import RecordRepository
from moto import mock_aws

TABLE = "test-schema-table"
OUTBOX = "test-schema-outbox"
TENANT = "t-acme"
_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_FIELD = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"


def _create_tables(dynamodb: Any) -> None:
    gsi = [
        {
            "IndexName": name,
            "KeySchema": [
                {"AttributeName": f"{name}PK", "KeyType": "HASH"},
                {"AttributeName": f"{name}SK", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }
        for name in ("GSI1", "GSI2")
    ]
    dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": a, "AttributeType": "S"}
            for a in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
        ],
        GlobalSecondaryIndexes=gsi,
        BillingMode="PAY_PER_REQUEST",
    )
    dynamodb.create_table(
        TableName=OUTBOX,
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
def repo(monkeypatch):
    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    import shared_utilities.outbox as outbox_mod

    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_tables(dynamodb)
        # The outbox module caches Table resources per name; a stale one from another
        # test would point outside this moto context.
        monkeypatch.setattr(outbox_mod, "_table_resource", {})
        repository = RecordRepository(table_name=TABLE, dynamodb_resource=dynamodb)
        with (
            patch("api.routes.block_versions._repository", repository),
        ):
            yield repository


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = TENANT
    ctx.user_id = "u-1"
    with (
        patch("api.routes.block_versions.get_current_context", return_value=ctx),
    ):
        yield ctx


def _seed(repo: RecordRepository, *, field_type: str = "string", items: str | None = None):
    field = Field(
        field_id=_FIELD,
        type=field_type,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        display_name="Title",
        constraints={"items": items} if items else {},
        capability_floor=Capability(searchable=True, filterable=True),
    )
    repo.put_field(TENANT, field)
    repo.put_block(
        TENANT,
        Block(
            block_id=_BLOCK,
            namespace="acme.editorial",
            scope=Scope.ASSET,
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
            latest_major=0,
        ),
    )
    repo.put_draft(
        TENANT,
        BlockVersion(
            block_id=_BLOCK,
            major=0,
            status=VersionStatus.DRAFT,
            fields=[BlockFieldReference(field_id=_FIELD, name="title")],
        ),
        expect_new=True,
    )


def _publish() -> tuple[int, dict]:
    path = f"/schemas/blocks/{_BLOCK}/draft/publish"
    event = {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "queryStringParameters": {},
        "pathParameters": None,
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {"stage": "test", "requestId": "r", "httpMethod": "POST", "path": path},
        "stageVariables": None,
    }
    result = app.resolve(event, MagicMock())
    return result["statusCode"], json.loads(result.get("body") or "{}")


def _outbox_rows() -> list[dict]:
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(OUTBOX)
    return table.scan(ConsistentRead=True)["Items"]


def _status(repo: RecordRepository) -> str:
    """``active`` once 1.0.0 is published, ``draft`` while only the draft exists."""
    version = repo.get_block_version(TENANT, _BLOCK, 1)
    if version is not None:
        return str(version.status)
    return str(repo.get_draft(TENANT, _BLOCK).status)


def _spy_transactions(repo: RecordRepository) -> list[list[dict]]:
    client = repo.table.meta.client
    real = client.transact_write_items
    calls: list[list[dict]] = []

    def spy(**kwargs):
        calls.append(kwargs["TransactItems"])
        return real(**kwargs)

    client.transact_write_items = spy
    return calls


def test_the_version_and_its_outbox_entry_commit_in_one_transaction(repo, context) -> None:
    _seed(repo)
    calls = _spy_transactions(repo)
    with patch("shared_utilities.outbox.publish_prepared", return_value=[False]):
        status, body = _publish()
    assert status == 200, body
    assert body["data"]["version"]["status"] == "active"

    publishes = [c for c in calls if any(i.get("Put", {}).get("TableName") == OUTBOX for i in c)]
    assert len(publishes) == 1
    puts = sorted(i["Put"]["TableName"] for i in publishes[0] if "Put" in i)
    assert puts == sorted([TABLE, OUTBOX])
    # The draft goes and the block's counters move in the same transaction.
    assert any("Delete" in i for i in publishes[0])
    assert any("Update" in i for i in publishes[0])


def test_a_refused_put_events_leaves_the_intent_for_the_relay(repo, context) -> None:
    _seed(repo)
    with patch("shared_utilities.outbox.publish_prepared", side_effect=RuntimeError("bus down")):
        status, _ = _publish()
    assert status == 200
    assert _status(repo) == "active"
    rows = _outbox_rows()
    assert len(rows) == 1
    assert rows[0]["detail_type"] == "BlockVersionPublished"
    detail = json.loads(rows[0]["detail_json"])
    assert detail["tenant_id"] == TENANT
    assert detail["namespace"] == "acme.editorial"
    assert "title" in detail["mapping"]["properties"]

    # The relay publishes it and clears the row.
    import shared_utilities.outbox as outbox_mod

    with patch("shared_utilities.outbox.publish_prepared", return_value=[True]) as send:
        result = outbox_mod.sweep(table_name=OUTBOX, min_age_seconds=0)
    assert result.published == 1
    assert send.call_args.args[0][0].event_id == rows[0]["event_id"]
    assert _outbox_rows() == []


def test_an_accepted_publish_clears_its_row(repo, context) -> None:
    _seed(repo)
    with patch("shared_utilities.outbox.publish_prepared", return_value=[True]):
        status, _ = _publish()
    assert status == 200
    assert _outbox_rows() == []


def test_a_lost_race_writes_neither_the_version_nor_the_intent(repo, context) -> None:
    """Another publish moved the block between this route's read and its write (SCHEMA-063)."""
    _seed(repo)
    block = repo.get_block(TENANT, _BLOCK)
    # A concurrent publish already advanced the counter this route will condition on.
    repo.put_block(TENANT, block.model_copy(update={"publish_seq": 1}))
    with (
        patch.object(repo, "get_block", return_value=block),
        patch("shared_utilities.outbox.publish_prepared", return_value=[True]) as send,
    ):
        status, body = _publish()
    assert status == 409, body
    assert "SCHEMA-063" in json.dumps(body)
    assert _outbox_rows() == []
    assert repo.get_block_version(TENANT, _BLOCK, 1) is None
    assert repo.get_draft(TENANT, _BLOCK) is not None
    send.assert_not_called()


def test_an_unmappable_major_is_422_and_writes_nothing(repo, context) -> None:
    _seed(repo, field_type="array")  # an array without an `items` type cannot be mapped
    with patch("shared_utilities.outbox.publish_prepared") as send:
        status, body = _publish()
    assert status == 422, body
    assert "SCHEMA-068" in json.dumps(body)
    assert _status(repo) == "draft"
    assert _outbox_rows() == []
    send.assert_not_called()
