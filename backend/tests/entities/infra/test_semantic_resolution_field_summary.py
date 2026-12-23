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
        validator.resolve_entity_artifact.assert_called_once_with("tenant-1", "blk-story", 1)

    def test_a_row_with_no_summary_in_system_is_unknown_without_a_call(self, repo, validator):
        repo.list_entity_types.side_effect = lambda partition: [
            {"entity_type_id": "person", "source_schema_id": "sch-system-entity-person"}
        ]
        assert semantic_resolution._field_sets(SYSTEM_TENANT_ID, "person") == {}
        validator.resolve_entity_artifact.assert_not_called()


class TestEdgeFields:
    def _contracts(self, tenant_id: str) -> dict[str, Any]:
        contracts, schema_ids, majors = semantic_resolution._relationship_contracts(tenant_id)
        return semantic_resolution._with_edge_fields(
            tenant_id, contracts, {"depicts", "mentions"}, schema_ids, majors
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


class TestRelationshipMajor:
    """Nothing pins major 1: the artifact is read at the row's newest live major."""

    def _resolve(self, repo, validator, row: dict) -> list[Any]:
        repo.list_relationship_types.side_effect = lambda partition: (
            [] if partition == SYSTEM_TENANT_ID else [row]
        )
        validator.resolve_relationship_artifact.return_value = None
        contracts, schema_ids, majors = semantic_resolution._relationship_contracts("tenant-1")
        semantic_resolution._with_edge_fields(
            "tenant-1", contracts, {"mentions"}, schema_ids, majors
        )
        return validator.resolve_relationship_artifact.call_args_list

    def test_after_a_second_major_is_published_the_artifact_is_read_at_major_two(
        self, repo, validator
    ):
        calls = self._resolve(repo, validator, {**_LEGACY_ROW, "resolvable_major": 2})
        assert [call.args for call in calls] == [("tenant-1", "blk-mentions", 2)]

    def test_a_row_with_no_major_is_read_at_major_one(self, repo, validator):
        calls = self._resolve(repo, validator, _LEGACY_ROW)
        assert [call.args for call in calls] == [("tenant-1", "blk-mentions", 1)]


class TestRowFieldSets:
    """A table's ``target`` and ``length`` columns name fields of the LINKED entities, so
    the resolver reads those types' field sets too (``ENTITYVIEW-049``)."""

    _INTERVIEW = {
        "entity_type_id": "interview",
        "fields": [
            {"name": "startTime", "type": "timecode"},
            {"name": "endTime", "type": "timecode"},
        ],
    }
    _STORY_NO_SUMMARY = {"entity_type_id": "story", "source_schema_id": "blk-story"}

    def test_reads_summaries_tenant_first_then_system(self, repo, validator):
        tenant_interview = {**self._INTERVIEW, "fields": [{"name": "format", "type": "string"}]}
        repo.list_entity_types.side_effect = lambda partition: (
            [self._INTERVIEW, _LOCATION_ROW]
            if partition == SYSTEM_TENANT_ID
            else [tenant_interview]
        )

        sets = semantic_resolution._row_field_sets("tenant-1", frozenset({"interview", "location"}))

        assert sets["interview"].names == frozenset({"format"})
        assert sets["location"].names == frozenset({"name", "coordinates"})
        validator.resolve_entity_artifact.assert_not_called()

    def test_a_type_with_no_row_or_no_summary_is_left_out(self, repo, validator):
        repo.list_entity_types.side_effect = lambda partition: (
            [self._INTERVIEW] if partition == SYSTEM_TENANT_ID else [self._STORY_NO_SUMMARY]
        )

        sets = semantic_resolution._row_field_sets(
            "tenant-1", frozenset({"interview", "story", "event"})
        )

        assert set(sets) == {"interview"}
        validator.resolve_entity_artifact.assert_not_called()

    def test_nothing_is_read_when_no_type_is_asked_for(self, repo):
        assert semantic_resolution._row_field_sets("tenant-1", frozenset()) == {}
        repo.list_entity_types.assert_not_called()

    def test_a_failed_catalog_read_skips_rather_than_raises(self, repo):
        repo.list_entity_types.side_effect = RuntimeError("dynamodb down")

        assert semantic_resolution._row_field_sets("tenant-1", frozenset({"interview"})) == {}

    def test_the_gate_judges_a_target_column_against_the_row_types(
        self, repo, validator, monkeypatch
    ):
        """End to end: the inputs the gate builds are enough for ``ENTITYVIEW-049`` to fire.

        The rule shipped once with only the PAGE type's field set resolved, so on a
        deployed tenant it skipped every time and a column naming no real field published.
        """
        from domain.view_semantics import validate_semantics

        person = {"entity_type_id": "person", "fields": [{"name": "name", "type": "string"}]}
        participants = {
            "relationship_type_id": "has-participant",
            "display_name": "Participants",
            "source_types": ["asset", "interview"],
            "target_types": ["person"],
            "origin": "tenant",
            "status": "active",
            "source_schema_id": "blk-participants",
            "fields": [{"name": "role", "type": "string"}],
        }
        repo.list_entity_types.side_effect = lambda partition: (
            [person, self._INTERVIEW] if partition == "tenant-1" else []
        )
        repo.list_relationship_types.side_effect = lambda partition: (
            [participants] if partition == "tenant-1" else []
        )
        for name in ("_known_workflow_ids", "_asset_predicate_fields", "_geo_types"):
            monkeypatch.setattr(semantic_resolution, name, lambda tenant_id: None)

        def definition(field: str) -> dict:
            return {
                "schemaVersion": "1",
                "entityTypeId": "person",
                "scope": "tenant",
                "sections": [
                    {
                        "id": "appears-in",
                        "component": "relationship-table",
                        "relationshipProfile": {
                            "relationshipType": "has-participant",
                            "tableColumns": [{"source": "target", "fields": [field]}],
                        },
                    }
                ],
            }

        def codes(field: str) -> list[str]:
            body = definition(field)
            inputs = semantic_resolution.build_resolution_inputs(body, "tenant-1", "person")
            return [finding.code for finding in validate_semantics(body, inputs)]

        assert codes("startTime") == []
        assert codes("notAFieldAnywhere") == ["ENTITYVIEW-049"]
