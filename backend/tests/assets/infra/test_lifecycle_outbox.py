"""Lifecycle commands record their events in the same transaction (Unit A outbox).

Against moto: a committed command leaves exactly its events in the outbox table until
they are published; a refused command (stale ``rev``) leaves the core AND the outbox
untouched; ``publish_committed`` clears what the bus accepted and keeps the rest for
the sweeper, with the identity (``event_id``) the write recorded.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

TABLE, OUTBOX = "test-assets-table", "test-asset-outbox"
T, A = "t1", "a1"
PK = f"TENANT#{T}#ASSET#{A}"


def _table(ddb, name):
    ddb.create_table(
        TableName=name,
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
    import shared_utilities.outbox as outbox_lib

    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    outbox_lib._table_resource.clear()
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _table(ddb, TABLE)
        _table(ddb, OUTBOX)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        r = AssetRepository(TABLE)
        r._table.put_item(
            Item={
                "PK": PK,
                "SK": "META#CORE",
                "entity_type": "asset_core",
                "asset_id": A,
                "tenant_id": T,
                "status": "active",
                "rev": 4,
            }
        )
        yield r, ddb.Table(OUTBOX)
    outbox_lib._table_resource.clear()


def test_a_command_records_its_event_with_the_change(repo):
    from domain.services import archive_asset

    r, outbox = repo
    result = archive_asset(r, T, A, "u1", expected_rev=4)

    (row,) = outbox.scan()["Items"]
    detail = json.loads(row["detail_json"])
    assert row["detail_type"] == "AssetStatusChanged"
    assert (detail["asset_id"], detail["after"], detail["rev"]) == (A, "archived", 5)
    assert row["event_id"] == result.outbox[0].event.event_id == detail["event_id"]
    assert r.find_meta_core(T, A)["rev"] == 5


def test_a_refused_command_records_nothing(repo):
    from domain.lifecycle import RevisionConflict
    from domain.services import AssetNotFoundForTrash, archive_asset

    r, outbox = repo
    with pytest.raises(RevisionConflict):
        archive_asset(r, T, A, "u1", expected_rev=3)
    with pytest.raises(AssetNotFoundForTrash):
        archive_asset(r, T, "missing", "u1", expected_rev=0)
    assert outbox.scan()["Items"] == []
    assert r.find_meta_core(T, A)["status"] == "active"


def test_a_repeated_command_is_a_noop_and_records_nothing(repo):
    from domain.services import archive_asset

    r, outbox = repo
    archive_asset(r, T, A, "u1", expected_rev=4)
    outbox_rows = outbox.scan()["Items"]
    again = archive_asset(r, T, A, "u1", expected_rev=5)
    assert again.changed is False and again.outbox == []
    assert outbox.scan()["Items"] == outbox_rows


def test_publish_clears_accepted_rows_and_keeps_the_rest(repo):
    from domain.services import archive_asset, unarchive_asset
    from infra.event_outbox import publish_committed

    r, outbox = repo
    first = archive_asset(r, T, A, "u1", expected_rev=4)
    with patch("shared_utilities.outbox.publish_prepared", return_value=[False]):
        assert publish_committed(first) == 1
    second = unarchive_asset(r, T, A, "u1", expected_rev=5)
    with patch("shared_utilities.outbox.publish_prepared", return_value=[True]) as sent:
        assert publish_committed(second) == 0
    assert sent.call_args.args[0][0].event_id == second.outbox[0].event.event_id
    (left,) = outbox.scan()["Items"]
    assert left["event_id"] == first.outbox[0].event.event_id  # for the sweeper
