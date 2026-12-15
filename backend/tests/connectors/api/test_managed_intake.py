"""The managed intake connector is seeded by the connectors domain (moto).

Created through the repository path ``POST /connectors`` uses (record, storage
registration and ConnectorCreated in one write), refreshed when the seed-owned fields
change (ConnectorUpdated), and left alone once an operator owns it. Its id is the one
the uploads domain's alias seed derives.
"""

from __future__ import annotations

import importlib
import json
import sys
import types
import uuid
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

TABLE, OUTBOX = "test-connectors", "test-connector-outbox"
BUCKET = "ml-dev-uploads-123456789012-us-east-1"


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
def seeding(monkeypatch):
    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    api = Path(__file__).resolve().parents[3] / "src" / "connectors" / "api"
    monkeypatch.syspath_prepend(str(api))
    monkeypatch.syspath_prepend(str(api.parent))
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _table(ddb, TABLE)
        _table(ddb, OUTBOX)
        from connectors.api.repository import ConnectorRepository
        from connectors.infra import connector_outbox

        repo = ConnectorRepository(connectors_table_name=TABLE, version_table_name="v")

        def recording(detail_type, performed_by, *, extra=None):
            entries: list = []

            def record_events(after):
                entries[:] = [
                    connector_outbox.record(
                        detail_type, after, performed_by=performed_by, extra=extra
                    )
                ]
                return list(entries)

            return record_events, entries

        fake_handler = types.SimpleNamespace(
            logger=types.SimpleNamespace(info=lambda *a, **k: None),
            recording=recording,
            repository=repo,
        )
        monkeypatch.setitem(sys.modules, "handler", fake_handler)
        monkeypatch.setitem(sys.modules, "infra.connector_outbox", connector_outbox)
        sys.modules.pop("managed_intake", None)
        managed_intake = importlib.import_module("managed_intake")
        yield managed_intake, repo, ddb.Table(OUTBOX)
        sys.modules.pop("managed_intake", None)


def _events(outbox):
    rows = sorted(outbox.scan()["Items"], key=lambda r: r["SK"])
    return [(r["detail_type"], json.loads(r["detail_json"])) for r in rows]


def _seed(mod, revision="1"):
    return mod.seed_managed_connector(
        tenant_id="default", bucket_name=BUCKET, bucket_region="us-east-1", revision=revision
    )


def test_the_seed_creates_the_connector_and_records_connector_created(seeding):
    mod, repo, outbox = seeding
    item = _seed(mod)
    expected_id = str(
        uuid.uuid5(
            uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"),
            f"medialake:connector:default:{BUCKET}",
        )
    )
    assert item["connector_id"] == expected_id
    stored = repo.get_connector(expected_id, "default")
    assert (stored["ownership"], stored["status"], stored["seededBy"]) == (
        "managed",
        "inactive",
        "cdk-seed",
    )
    # The S3 type's declared settings, verbatim.
    assert stored["config"] == {
        "bucketName": BUCKET,
        "bucketRegion": "us-east-1",
        "uploadPermission": "read_write",
        # scratch/ shares the bucket but is ephemeral and never an asset.
        "prefixFilter": {"include": [], "exclude": ["scratch/"]},
    }
    assert repo.storage_registered("default", BUCKET)[0] == {expected_id: ""}
    ((detail_type, detail),) = _events(outbox)
    assert detail_type == "ConnectorCreated" and detail["ingest_state"] == "paused"
    assert detail["upload_permission"] == "read_write"
    assert detail["storage"]["bucket"] == BUCKET and detail["storage"]["ownership"] == "managed"


def test_a_redeploy_with_no_change_records_nothing(seeding):
    mod, _repo, outbox = seeding
    _seed(mod)
    _seed(mod, revision="2")
    assert len(_events(outbox)) == 1


def test_a_changed_seed_field_is_recorded_as_connector_updated(seeding, monkeypatch):
    mod, repo, outbox = seeding
    item = _seed(mod)
    monkeypatch.setitem(mod.SEED_OWNED_FIELDS, "name", "Media Lake intake (renamed)")
    _seed(mod, revision="2")
    detail_type, detail = _events(outbox)[-1]
    assert detail_type == "ConnectorUpdated" and detail["updated_fields"] == ["name"]
    assert repo.get_connector(item["connector_id"], "default")["config_rev"] == 2


def test_an_operator_owned_connector_is_left_alone(seeding, monkeypatch):
    mod, repo, outbox = seeding
    item = _seed(mod)
    repo.update_connector("default", item["connector_id"], {"seededBy": "operator"}, "u1")
    monkeypatch.setitem(mod.SEED_OWNED_FIELDS, "name", "changed")
    assert _seed(mod, revision="2") is None
    assert repo.get_connector(item["connector_id"], "default")["name"] == "Media Lake intake"
    assert len(_events(outbox)) == 1
