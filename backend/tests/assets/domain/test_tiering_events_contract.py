"""Storage-tiering events conform to their shipped contracts.

Every event the asset service publishes about a placement or retrieval is built here with
the fields the routes, the follow-ups and the sweep set, and validated against the schema
under ``contracts/events`` so the shape cannot drift from what the audit service, the
notifications bridge and the async-job router read.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from domain.events import (
    ArchiveRetrievalCompleted,
    ArchiveRetrievalExpired,
    ArchiveRetrievalStarted,
    EffectiveStorageClassChanged,
    StorageTierBulkCompleted,
    StorageTierChanged,
    StorageTierRequested,
    StorageTierRequestFailed,
)

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_SCHEMAS = {
    "StorageTierRequested": "storage-tier-requested.schema.json",
    "StorageTierChanged": "storage-tier-changed.schema.json",
    "StorageTierRequestFailed": "storage-tier-request-failed.schema.json",
    "ArchiveRetrievalStarted": "archive-retrieval-started.schema.json",
    "ArchiveRetrievalCompleted": "archive-retrieval-completed.schema.json",
    "ArchiveRetrievalExpired": "archive-retrieval-expired.schema.json",
    "EffectiveStorageClassChanged": "effective-storage-class-changed.schema.json",
    "StorageTierBulkCompleted": "storage-tier-bulk-completed.schema.json",
}


def _errors(event) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    detail = dataclasses.asdict(event)
    detail_type = detail.pop("detail_type")
    source = detail.pop("source")
    schema = json.loads((_EVENTS / _SCHEMAS[detail_type]).read_text())
    resources = []
    for defs_path in sorted(_EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    envelope = {"detail-type": detail_type, "source": source, "detail": detail}
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    return [error.message for error in validator.iter_errors(envelope)]


_COMMON = {"asset_id": "a1", "tenant_id": "t1", "representation_id": "rep-1", "request_id": "tp-1"}


@pytest.mark.parametrize(
    "event",
    [
        StorageTierRequested(
            **_COMMON,
            connector_id="conn-1",
            from_storage_class="STANDARD",
            target_storage_class="DEEP_ARCHIVE",
            direction="colder",
            requested_by="u1",
        ),
        StorageTierChanged(
            **_COMMON,
            from_storage_class="STANDARD",
            storage_class="DEEP_ARCHIVE",
            storage_tier="offline",
            requested_by="u1",
            bulk_id="tb-1",
        ),
        StorageTierRequestFailed(**_COMMON, kind="retrieve", error="AccessDenied"),
        ArchiveRetrievalStarted(
            **_COMMON, connector_id="conn-1", storage_class="GLACIER", retrieval_tier="Bulk", days=7
        ),
        ArchiveRetrievalStarted(
            **_COMMON, storage_class="INTELLIGENT_TIERING", retrieval_tier="Standard", days=None
        ),
        ArchiveRetrievalCompleted(**_COMMON, restore_expiry="2026-12-21T00:00:00Z"),
        ArchiveRetrievalCompleted(**_COMMON, restore_expiry=None),
        ArchiveRetrievalExpired(**_COMMON, storage_class="DEEP_ARCHIVE"),
        StorageTierBulkCompleted(
            tenant_id="t1",
            bulk_id="tb-1",
            target_storage_class="GLACIER",
            total=3,
            completed=2,
            refused=1,
        ),
        EffectiveStorageClassChanged(
            asset_id="a1",
            tenant_id="t1",
            representation_id="rep-1",
            asset_effective_storage_class="GLACIER",
            asset_effective_storage_status="available",
            representation_effective_storage_class="GLACIER",
            triggering_location_id="loc-1",
        ),
    ],
    ids=lambda e: type(e).__name__,
)
def test_published_events_conform(event):
    assert _errors(event) == []


def test_every_schema_has_a_valid_fixture():
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    resources = []
    for defs_path in sorted(_EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    registry = Registry().with_resources(resources)
    for name in [
        *_SCHEMAS.values(),
        "storage-tier-bulk-completed.schema.json",
        "asset-storage-class-changed.schema.json",
    ]:
        stem = name.removesuffix(".schema.json")
        schema = json.loads((_EVENTS / name).read_text())
        fixture = json.loads((_EVENTS / "fixtures" / f"{stem}.valid.json").read_text())
        errors = list(Draft202012Validator(schema, registry=registry).iter_errors(fixture))
        assert errors == [], (name, [e.message for e in errors])
