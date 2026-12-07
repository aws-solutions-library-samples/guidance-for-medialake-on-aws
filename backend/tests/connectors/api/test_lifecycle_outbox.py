"""Connector lifecycle events are recorded in the same write as the change (outbox).

Against moto: create, an operator change and delete each leave exactly their event in
the connector outbox with the connector's state AFTER the change; a write based on a
stale ``config_rev`` is refused and records nothing; delete releases the storage in
the same transaction.
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorChanged, ConnectorRepository
from connectors.domain.lifecycle_events import (
    CREATED,
    DELETED,
    DISABLED,
    connector_event_detail,
)
from connectors.infra import connector_outbox

TABLE, OUTBOX = "test-connectors", "test-connector-outbox"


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
    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _table(ddb, TABLE)
        _table(ddb, OUTBOX)
        yield (
            ConnectorRepository(connectors_table_name=TABLE, version_table_name="v"),
            ddb.Table(OUTBOX),
        )


def _record(detail_type):
    return lambda after: [connector_outbox.record(detail_type, after, performed_by="u1")]


def _events(outbox):
    rows = sorted(outbox.scan()["Items"], key=lambda r: r["SK"])
    return [(r["detail_type"], json.loads(r["detail_json"])) for r in rows]


def _create(repo, prefix="news/"):
    return repo.create_connector(
        "t1",
        {
            "name": "news",
            "connector_type": "s3",
            # The S3 type's declared settings, as the create route stores them.
            "config": {"bucketName": "media", "bucketRegion": "eu-west-1", "prefix": prefix},
        },
        "u1",
        extra_fields={"deployment_account_id": "111122223333"},
        record_events=_record(CREATED),
    )


def test_create_records_connector_created_with_the_whole_connector(repo):
    r, outbox = repo
    item = _create(r)
    ((detail_type, detail),) = _events(outbox)
    assert detail_type == CREATED
    assert detail["connector_id"] == detail["connectorId"] == item["connector_id"]
    assert detail["config_rev"] == 1 and detail["ingest_state"] == "enabled"
    assert detail["storage"] == {
        "provider": "s3",
        "bucket": "media",
        "region": "eu-west-1",
        "prefix": "news/",
        "ownership": "customer",
        "account_id": "111122223333",
    }
    assert "iam_role_arn" not in detail  # credentials stay in the connectors domain


def test_a_refused_create_records_nothing(repo):
    r, outbox = repo
    _create(r)
    # By name: the suite loads domain.storage_identity under two module names.
    with pytest.raises(Exception, match="overlaps") as exc:
        _create(r, prefix="news/2026/")
    assert type(exc.value).__name__ == "StorageOverlap"
    assert len(_events(outbox)) == 1


def test_a_change_records_the_state_after_it_and_a_stale_one_records_nothing(repo):
    r, outbox = repo
    item = _create(r)
    cid = item["connector_id"]
    after = r.apply_change(
        "t1", cid, {"status": "inactive"}, "u1", current=item, record_events=_record(DISABLED)
    )
    assert after["config_rev"] == 2
    _created, (detail_type, detail) = _events(outbox)
    assert (detail_type, detail["config_rev"], detail["ingest_state"]) == (DISABLED, 2, "paused")
    with pytest.raises(ConnectorChanged):
        r.apply_change(
            "t1", cid, {"status": "active"}, "u1", current=item, record_events=_record(DISABLED)
        )
    assert len(_events(outbox)) == 2
    assert r.get_connector(cid, "t1")["status"] == "inactive"


def test_delete_records_the_mode_and_releases_the_storage(repo):
    r, outbox = repo
    item = _create(r)
    r.apply_change(
        "t1",
        item["connector_id"],
        {
            "status": "deleted",
            "deleted_at": "2026-11-14T00:00:00Z",
            "deletion_mode": "archive_assets",
        },
        "u1",
        current=item,
        record_events=_record(DELETED),
        release_storage=True,
    )
    detail_type, detail = _events(outbox)[-1]
    assert detail_type == DELETED
    assert (detail["mode"], detail["deletion_mode"], detail["ingest_state"]) == (
        "archive_assets",
        "archive_assets",
        "deleted",
    )
    assert r.storage_registered("t1", "media")[0] == {}
    _create(r)  # the storage can be watched again


def test_only_lifecycle_events_can_be_built():
    with pytest.raises(ValueError):
        connector_event_detail(
            "ConnectorSyncStarted", {"connector_id": "c", "tenant_id": "t"}, performed_by="u"
        )


def test_a_record_from_before_revisions_changes_to_revision_2(repo):
    # Connectors written before config_rev existed. Their events and
    # snapshots now say revision 1, so their first change must be 2 or the assets
    # projection drops it as a redelivery.
    r, outbox = repo
    item = _create(r)
    cid = item["connector_id"]
    r._connectors_table.update_item(
        Key={"PK": r._connector_pk("t1", cid), "SK": "INFO"}, UpdateExpression="REMOVE config_rev"
    )
    legacy = r.get_connector(cid, "t1")
    assert "config_rev" not in legacy
    after = r.apply_change(
        "t1", cid, {"status": "inactive"}, "u1", current=legacy, record_events=_record(DISABLED)
    )
    assert after["config_rev"] == 2
    _created, (detail_type, detail) = _events(outbox)
    assert (detail_type, detail["config_rev"]) == (DISABLED, 2)
