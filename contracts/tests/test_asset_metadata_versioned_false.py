"""AssetMetadataUpdated tolerates the versioned:false shape.

A non-versioned namespace write emits AssetMetadataUpdated WITHOUT meta_version
or alias (there is no MetaVersion). The contract must accept that when
versioned=false, and still require meta_version/alias otherwise.
"""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
EVENTS_DIR = CONTRACTS_DIR / "events"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator() -> Draft202012Validator:
    resources = [
        (c["$id"], Resource(contents=c, specification=DRAFT202012))
        for c in (_load(p) for p in EVENTS_DIR.glob("*.schema.json"))
    ]
    registry = Registry().with_resources(resources)
    schema = _load(EVENTS_DIR / "asset-metadata-updated.schema.json")
    return Draft202012Validator(schema, registry=registry)


_BASE_DETAIL = {
    "tenant_id": "tenant-9f2c1a44-7b1e-4d8a-9c3f-1a2b3c4d5e6f",
    "scope": "asset",
    "grain": "whole",
    "resource_id": "asset-1",
    "namespace": "dc",
    "compliance_status": "compliant",
    "created_by": "user-1",
    "at": "2026-07-13T10:15:47.900Z",
}


def test_versioned_false_without_meta_version_conforms():
    event = {
        "detail-type": "AssetMetadataUpdated",
        "source": "media-lake.assets",
        "detail": {**_BASE_DETAIL, "versioned": False},
    }
    _validator().validate(event)


def test_versioned_default_requires_meta_version_and_alias():
    # Absent versioned (defaults true) → meta_version + alias required.
    event = {
        "detail-type": "AssetMetadataUpdated",
        "source": "media-lake.assets",
        "detail": {**_BASE_DETAIL},  # no meta_version/alias, no versioned flag
    }
    errors = list(_validator().iter_errors(event))
    assert errors, "expected meta_version/alias to be required when versioned is not false"


def test_versioned_true_with_meta_version_conforms():
    event = {
        "detail-type": "AssetMetadataUpdated",
        "source": "media-lake.assets",
        "detail": {**_BASE_DETAIL, "meta_version": 1, "alias": "production"},
    }
    _validator().validate(event)
