"""Field sets and edge fields come off the catalog rows.

A seeded type's field set was resolved through the tenant blocks route, which cannot
see a SYSTEM block, so every seeded type validated as "field set unknown". And a platform
view's edge fields were resolved on behalf of SYSTEM, which the authorizer refuses — one
401 per referenced contract at every hydration. Both publish events now carry a field
summary and the projection stores it, so neither question needs the Schema Service.

"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from infra import semantic_resolution
from infra.repositories import SYSTEM_TENANT_ID

_LOCATION_ROW = {
    "entity_type_id": "location",
    "source_schema_id": "sch-system-entity-location",
    "fields": [
        {"name": "name", "type": "string"},
        {"name": "coordinates", "type": "geoPoint"},
    ],
}

_DEPICTS_ROW = {
    "relationship_type_id": "depicts",
    "display_name": "Depicts",
    "source_types": ["location"],
    "target_types": ["narrative-location"],
    "origin": "system",
    "status": "active",
    "source_schema_id": "sch-system-relationship-depicts",
    "fields": [{"name": "depictionScope", "type": "enum"}, {"name": "note", "type": "string"}],
}

_LEGACY_ROW = {
    "relationship_type_id": "mentions",
    "display_name": "Mentions",
    "origin": "tenant",
    "status": "active",
    "source_schema_id": "blk-mentions",
}


@pytest.fixture
def repo(monkeypatch) -> MagicMock:
    fake = MagicMock()
    fake.list_entity_types.side_effect = lambda partition: (
        [_LOCATION_ROW] if partition == SYSTEM_TENANT_ID else []
    )
    fake.list_relationship_types.side_effect = lambda partition: (
        [_DEPICTS_ROW] if partition == SYSTEM_TENANT_ID else [_LEGACY_ROW]
    )
    monkeypatch.setattr(semantic_resolution, "_entity_repository", fake)
    return fake


@pytest.fixture
def validator(monkeypatch) -> MagicMock:
    fake = MagicMock()
    monkeypatch.setattr(semantic_resolution, "_schema_validator", lambda: fake)
    return fake


class TestFieldSets:
    def test_a_seeded_type_resolves_from_its_row_for_a_tenant(self, repo, validator):
        sets = semantic_resolution._field_sets("tenant-1", "location")
        assert sets["location"].names == frozenset({"name", "coordinates"})
        assert sets["location"].types["coordinates"] == "geoPoint"
        validator.resolve_entity_artifact.assert_not_called()

    def test_the_system_partition_resolves_from_its_row_too(self, repo, validator):
        """Previously skipped outright: a platform view was always "unchecked"."""
        sets = semantic_resolution._field_sets(SYSTEM_TENANT_ID, "location")
        assert "coordinates" in sets["location"].names
        validator.resolve_entity_artifact.assert_not_called()

    def test_a_row_with_no_summary_falls_back_to_the_artifact_for_a_tenant(self, repo, validator):
        repo.list_entity_types.side_effect = lambda partition: (
            [{"entity_type_id": "story", "source_schema_id": "blk-story"}]
            if partition == "tenant-1"
            else []
        )
        artifact = MagicMock(compiled_schema={"properties": {"headline": {"type": "string"}}})
        validator.resolve_entity_artifact.return_value = artifact
        sets = semantic_resolution._field_sets("tenant-1", "story")
        assert sets["story"].names == frozenset({"headline"})
        validator.resolve_entity_artifact.assert_called_once_with("tenant-1", "blk-story")

    def test_a_row_with_no_summary_in_system_is_unknown_without_a_call(self, repo, validator):
        repo.list_entity_types.side_effect = lambda partition: [
            {"entity_type_id": "person", "source_schema_id": "sch-system-entity-person"}
        ]
        assert semantic_resolution._field_sets(SYSTEM_TENANT_ID, "person") == {}
        validator.resolve_entity_artifact.assert_not_called()


class TestEdgeFields:
    def _contracts(self, tenant_id: str) -> dict[str, Any]:
        contracts, schema_ids = semantic_resolution._relationship_contracts(tenant_id)
        return semantic_resolution._with_edge_fields(
            tenant_id, contracts, {"depicts", "mentions"}, schema_ids
        )

    def test_a_projected_summary_needs_no_resolve(self, repo, validator):
        validator.resolve_relationship_artifact.return_value = None
        contracts = self._contracts("tenant-1")
        assert contracts["depicts"].edge_fields == frozenset({"depictionScope", "note"})
        resolved = [c.args[1] for c in validator.resolve_relationship_artifact.call_args_list]
        # Only the contract whose row carries no summary is resolved.
        assert resolved == ["blk-mentions"]

    def test_the_system_partition_never_asks_the_schema_service(self, repo, validator):
        """The 401 per contract the slice-3 hydration logged: a SYSTEM row with no summary
        stays unknown rather than costing a doomed call."""
        repo.list_relationship_types.side_effect = lambda partition: [
            _DEPICTS_ROW,
            {**_LEGACY_ROW, "origin": "system"},
        ]
        contracts = self._contracts(SYSTEM_TENANT_ID)
        assert contracts["depicts"].edge_fields == frozenset({"depictionScope", "note"})
        assert contracts["mentions"].edge_fields is None
        validator.resolve_relationship_artifact.assert_not_called()
