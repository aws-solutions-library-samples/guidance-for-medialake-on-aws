"""User metadata writes announce themselves in the contract shape (ML-AST-026, Unit E).

``domain.metadata_events.user_write_events`` builds the events for every user patch,
including description and tag edits on ``descriptive.base``. Each one is validated
against the shipped ``contracts/events`` schema so the shape cannot drift again.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from domain.metadata_events import user_write_events

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_SCHEMAS = {
    "AssetMetadataUpdated": "asset-metadata-updated.schema.json",
    "MetadataAliasUpdated": "metadata-alias-updated.schema.json",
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


def _events(results):
    return user_write_events(
        tenant_id="t1",
        asset_id="a1",
        user_id="u1",
        principal_type="user",
        compliance_status="unvalidated",
        results=results,
        at="2026-11-13T00:00:00Z",
    )


@pytest.mark.parametrize("from_version", [None, 3])
def test_a_versioned_production_write_conforms(from_version):
    events = _events(
        [
            {
                "namespace": "descriptive.base",
                "version": 4,
                "from_version": from_version,
                "state": "production",
                "versioned": True,
            }
        ]
    )
    assert [e.detail_type for e in events] == ["AssetMetadataUpdated", "MetadataAliasUpdated"]
    for event in events:
        assert _errors(event) == []
    assert events[1].from_version == from_version


def test_a_non_versioned_write_conforms_and_moves_no_alias():
    events = _events(
        [{"namespace": "notes", "version": None, "state": "production", "versioned": False}]
    )
    assert [e.detail_type for e in events] == ["AssetMetadataUpdated"]
    assert _errors(events[0]) == []


def test_candidate_and_superseded_writes_are_not_announced():
    assert (
        _events(
            [
                {"namespace": "dc", "version": 2, "state": "candidate", "versioned": True},
                {
                    "namespace": "dc",
                    "version": 3,
                    "state": "production",
                    "versioned": True,
                    "superseded": True,
                },
            ]
        )
        == []
    )
