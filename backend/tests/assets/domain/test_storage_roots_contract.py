"""The storage-root projection reads connector lifecycle events as their contract defines.

Consumer conformance: each sample is first validated against its shipped schema
(``contracts/events/connector-*.schema.json``), so the projection is only ever tested
against events a conforming producer may send. It must then read the storage identity,
state and revision from the documented fields, and must not need any other field: the
minimal sample carries only what the schema requires.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.storage_roots import IngestState, root_from_connector_event

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_SCHEMAS = {
    "ConnectorCreated": "connector-created.schema.json",
    "ConnectorUpdated": "connector-updated.schema.json",
    "ConnectorEnabled": "connector-enabled.schema.json",
    "ConnectorDisabled": "connector-disabled.schema.json",
    "ConnectorDeleted": "connector-deleted.schema.json",
}

#: Only the schema's required fields, plus the storage block the root is made of.
_MINIMAL = {
    "tenant_id": "tenant-1",
    "connector_id": "8c1e2f3a-4b5c-4d6e-8f70-123456789abc",
    "config_rev": 3,
    "connector_type": "s3",
    "status": "active",
    "ingest_state": "enabled",
    "event_id": "evt-3",
    "storage": {
        "provider": "s3",
        "bucket": "acme-masters",
        "region": "eu-west-1",
        "prefix": "masters/",
        "ownership": "customer",
    },
}


def _validate(detail_type: str, detail: dict) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    schema = json.loads((_EVENTS / _SCHEMAS[detail_type]).read_text())
    resources = []
    for defs_path in sorted(_EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    envelope = {"detail-type": detail_type, "source": "media-lake.connectors", "detail": detail}
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    return [error.message for error in validator.iter_errors(envelope)]


_CASES = [
    ("ConnectorCreated", {}, IngestState.ENABLED),
    ("ConnectorUpdated", {"updated_fields": ["name"]}, IngestState.ENABLED),
    ("ConnectorEnabled", {"enabled": True}, IngestState.ENABLED),
    ("ConnectorDisabled", {"enabled": False, "ingest_state": "paused"}, IngestState.PAUSED),
    (
        "ConnectorDeleted",
        {"ingest_state": "deleted", "deletion_mode": "archive_assets", "mode": "archive_assets"},
        IngestState.DELETED,
    ),
]


@pytest.mark.parametrize(("detail_type", "extra", "state"), _CASES)
def test_reads_every_lifecycle_event_from_its_contract(detail_type, extra, state):
    detail = {**_MINIMAL, **extra}
    assert _validate(detail_type, detail) == []
    root = root_from_connector_event(detail_type, detail, now_iso="2026-11-17T00:00:00Z")
    assert root.root_id == _MINIMAL["connector_id"]
    assert root.config_rev == 3
    assert root.locator.bucket == "acme-masters"
    assert root.locator.region == "eu-west-1"
    assert root.locator.prefix == "masters/"
    assert root.ingest_state is state
    if detail_type == "ConnectorDeleted":
        assert root.deletion_mode == "archive_assets"


def test_a_connector_without_storage_conforms_and_has_no_root():
    detail = {**_MINIMAL, "connector_type": "tams", "storage": None}
    assert _validate("ConnectorCreated", detail) == []
    assert root_from_connector_event("ConnectorCreated", detail, now_iso="x") is None


def test_the_account_of_another_accounts_bucket_is_kept():
    detail = {**_MINIMAL, "storage": {**_MINIMAL["storage"], "account_id": "111122223333"}}
    assert _validate("ConnectorCreated", detail) == []
    root = root_from_connector_event("ConnectorCreated", detail, now_iso="x")
    assert root.locator.account_id == "111122223333"
