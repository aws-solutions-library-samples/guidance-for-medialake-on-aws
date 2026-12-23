"""Connector lifecycle events conform to contracts/events (producer conformance).

Each event is built exactly as the connectors API records it (``connector_outbox.record``)
and validated against its shipped schema, so the event shape cannot drift.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from connectors.domain import lifecycle_events as le
from connectors.infra import connector_outbox

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_SCHEMAS = {
    le.CREATED: "connector-created.schema.json",
    le.UPDATED: "connector-updated.schema.json",
    le.ENABLED: "connector-enabled.schema.json",
    le.DISABLED: "connector-disabled.schema.json",
    le.DELETED: "connector-deleted.schema.json",
}

_RECORD = {
    "connector_id": "8c1e2f3a-4b5c-4d6e-8f70-123456789abc",
    "tenant_id": "tenant-1",
    "config_rev": 4,
    "connector_type": "s3",
    "name": "masters",
    "status": "active",
    "ownership": "customer",
    "config": {
        "bucketName": "acme-masters",
        "bucketRegion": "eu-west-1",
        "prefix": "masters/",
        "iamRoleArn": "arn:aws:iam::111122223333:role/secret-ish",
        "uploadPermission": "read_only",
        "prefixFilter": {"include": ["masters/"], "exclude": []},
    },
}


#: A connector that copies from another storage system into a landing bucket.
_LANDING = {
    "connector_id": "11111111-4b5c-4d6e-8f70-123456789abc",
    "tenant_id": "tenant-1",
    "config_rev": 2,
    "connector_type": "gcs",
    "name": "from the cloud",
    "status": "active",
    "ownership": "customer",
    "lambda_function_name": "fn",
    "landing_bucket_name": "ml2-dev-connector-11111111-xabcdef0",
    "landing_bucket_region": "us-east-1",
    "config": {"sourceBucket": "their-bucket", "projectId": "proj"},
    "source_storage": {"provider": "gcs", "bucket": "their-bucket", "account": "proj"},
}


def _errors(entry) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    event = entry.event
    schema = json.loads((_EVENTS / _SCHEMAS[event.detail_type]).read_text())
    resources = []
    for defs_path in sorted(_EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    envelope = {
        "detail-type": event.detail_type,
        "source": event.source,
        "detail": json.loads(event.detail_json),
    }
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    return [error.message for error in validator.iter_errors(envelope)]


@pytest.mark.parametrize(
    ("detail_type", "record", "extra"),
    [
        (le.CREATED, _RECORD, None),
        (le.UPDATED, _RECORD, {"updated_fields": ["name"]}),
        (le.ENABLED, _RECORD, {"reason": "connectivity"}),
        (le.DISABLED, {**_RECORD, "status": "inactive"}, None),
        (
            le.DELETED,
            {**_RECORD, "status": "deleted", "deletion_mode": "orphan_assets", "deleted_at": "x"},
            None,
        ),
        (
            le.CREATED,
            {**_RECORD, "connector_type": "tams", "config": {}},
            None,
        ),
        (le.CREATED, _LANDING, None),
        (le.UPDATED, {**_LANDING, "status": "awaiting_setup"}, {"updated_fields": ["status"]}),
        (le.UPDATED, {**_LANDING, "connector_type": "azure-blob"}, {"updated_fields": ["name"]}),
        (le.UPDATED, {**_LANDING, "connector_type": "box"}, {"updated_fields": ["name"]}),
        (
            le.UPDATED,
            {k: v for k, v in _LANDING.items() if k != "source_storage"},
            {"updated_fields": ["name"]},
        ),
    ],
)
def test_every_lifecycle_event_conforms(detail_type, record, extra):
    entry = connector_outbox.record(detail_type, record, performed_by="u1", extra=extra)
    assert _errors(entry) == []
    detail = json.loads(entry.event.detail_json)
    assert "secret-ish" not in json.dumps(detail)


def _errors_after(mutate) -> list[str]:
    """The schema errors of a landing connector's event after ``mutate`` changed its detail."""
    from types import SimpleNamespace

    entry = connector_outbox.record(
        le.UPDATED, _LANDING, performed_by="u1", extra={"updated_fields": ["name"]}
    )
    detail = json.loads(entry.event.detail_json)
    mutate(detail)
    event = SimpleNamespace(
        detail_type=entry.event.detail_type,
        source=entry.event.source,
        detail_json=json.dumps(detail),
    )
    return _errors(SimpleNamespace(event=event))


class TestLandingContract:
    def test_the_unchanged_event_conforms(self):
        assert _errors_after(lambda d: None) == []

    def test_the_event_carries_both_storages(self):
        detail = json.loads(
            connector_outbox.record(le.UPDATED, _LANDING, performed_by="u1").event.detail_json
        )
        assert detail["storage"]["ownership"] == "landing"
        assert detail["source_storage"]["provider"] == "gcs"

    def test_an_unknown_ownership_is_refused(self):
        assert _errors_after(lambda d: d["storage"].update(ownership="shared"))

    def test_an_unknown_source_provider_is_refused(self):
        assert _errors_after(lambda d: d["source_storage"].update(provider="ftp"))
        assert _errors_after(lambda d: d["source_storage"].update(provider="s3"))

    def test_a_source_without_a_provider_is_refused(self):
        assert _errors_after(lambda d: d["source_storage"].pop("provider"))

    def test_an_empty_source_bucket_is_refused(self):
        assert _errors_after(lambda d: d["source_storage"].update(bucket=""))

    def test_an_unknown_connector_type_is_refused(self):
        assert _errors_after(lambda d: d.update(connector_type="ftp"))

    def test_a_source_storage_is_optional(self):
        assert _errors_after(lambda d: d.pop("source_storage")) == []


class TestStorageRootSnapshot:
    """``GET /connectors/storage-roots`` items: the event the connector would publish now."""

    def test_a_live_connector_is_an_updated_event_at_its_revision(self):
        snap = le.storage_root_snapshot(_RECORD)
        assert snap["detailType"] == le.UPDATED
        detail = snap["detail"]
        assert detail["config_rev"] == 4
        assert detail["ingest_state"] == "enabled"
        assert detail["storage"]["bucket"] == "acme-masters"
        assert detail["storage"]["prefix"] == "masters/"

    def test_a_deleted_connector_is_a_deleted_event(self):
        snap = le.storage_root_snapshot(
            {**_RECORD, "status": "deleted", "deletion_mode": "keep_assets"}
        )
        assert snap["detailType"] == le.DELETED
        assert snap["detail"]["ingest_state"] == "deleted"
        assert snap["detail"]["deletion_mode"] == "keep_assets"

    def test_a_paused_connector_is_paused(self):
        assert (
            le.storage_root_snapshot({**_RECORD, "status": "inactive"})["detail"]["ingest_state"]
            == "paused"
        )

    def test_credentials_are_never_in_a_snapshot(self):
        assert "secret-ish" not in json.dumps(le.storage_root_snapshot(_RECORD))
