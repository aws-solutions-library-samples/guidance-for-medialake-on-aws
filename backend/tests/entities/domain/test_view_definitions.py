"""Unit tests for domain/view_definitions.py (pure, no AWS).

Covers:
- structural validation round-trips against the contracts JSON Schema
  (valid definition passes; closed component enum; missing schemaVersion;
  raw style values rejected by the closed style shape),
- the ``VIEW#{entityTypeId}#…`` sort-key convention (all five row kinds),
- scope→partition mapping (wire vocab in, store vocab out — ENTITYVIEW-007
  on anything else),
- occ rules (initial revision, increment on save),
- draft row shape (snake_case attrs, definition stored verbatim),
- the bundled schema copy staying byte-identical to the contracts artifact.
"""

import json
from pathlib import Path

import pytest
from domain.errors import InvalidScopeError
from domain.view_definitions import (
    INITIAL_REVISION,
    SYSTEM_PARTITION_TENANT_ID,
    active_sk,
    build_draft_row,
    draft_sk,
    flags_sk,
    next_revision,
    partition_tenant_for_scope,
    scope_for_partition,
    validate_definition,
    version_sk,
    wizard_sk,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _valid_definition(**overrides) -> dict:
    """A minimal structurally valid definition, override-friendly."""
    definition = {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "arrangement": "rail",
        "header": {
            "titleBinding": "name",
            "subtitleBindings": ["role", "organization"],
            "keyArt": False,
            "breadcrumb": True,
        },
        "groups": [{"id": "grp-main", "label": "Overview", "chipLabel": "Overview"}],
        "sections": [
            {
                "id": "sec-meta",
                "component": "metadata-table",
                "label": "Details",
                "visible": True,
                "placement": {"rail": True},
                "bindings": {"namespace": "core"},
            },
            {
                "id": "sec-filmography",
                "component": "relationship-table",
                "placement": {"group": "grp-main", "zone": "a", "span": 2},
                "relationshipProfile": {
                    "relationshipType": "memberOf",
                    "renderer": "table",
                    "targetFields": ["name"],
                    "edgeFields": ["role"],
                    "sort": {"field": "name", "direction": "asc"},
                    "pageSize": 25,
                    "previewSize": 5,
                },
                "style": {"density": "compact", "aspect": "16:9"},
            },
        ],
        "graph": {
            "enabled": True,
            "defaultDepth": 2,
            "allowedDepths": [1, 2, 3],
            "relationshipTypeAllowList": ["memberOf"],
            "launchPoints": {"headerAction": True, "launcherSection": False},
        },
        "actions": [
            {
                "placement": "header",
                "actionType": "workflow-trigger",
                "workflowId": "wf-123",
                "label": "Send to review",
            }
        ],
    }
    definition.update(overrides)
    return definition


class TestStructuralValidation:
    """validate_definition against the contracts schema (round-trips)."""

    def test_valid_definition_passes(self):
        assert validate_definition(_valid_definition()) == []

    def test_component_outside_closed_enum_fails_with_field_path(self):
        definition = _valid_definition()
        definition["sections"][0]["component"] = "hero-banner"

        errors = validate_definition(definition)

        assert errors, "unknown component must fail"
        fields = {e.field for e in errors}
        assert "sections.0.component" in fields
        by_field = {e.field: e for e in errors}
        assert by_field["sections.0.component"].rule == "enum"

    def test_missing_schema_version_fails(self):
        definition = _valid_definition()
        del definition["schemaVersion"]

        errors = validate_definition(definition)

        assert any(e.rule == "required" and "schemaVersion" in e.message for e in errors)

    def test_wrong_schema_version_fails(self):
        errors = validate_definition(_valid_definition(schemaVersion="2"))
        assert any(e.field == "schemaVersion" for e in errors)

    def test_raw_style_value_rejected_by_closed_shape(self):
        """No field can carry raw style values — the style shape is closed."""
        definition = _valid_definition()
        definition["sections"][0]["style"] = {"backgroundColor": "#ff0000"}

        errors = validate_definition(definition)

        assert any(
            e.field == "sections.0.style" and e.rule == "additionalProperties" for e in errors
        )

    def test_style_preset_outside_enum_rejected(self):
        definition = _valid_definition()
        definition["sections"][0]["style"] = {"density": "12px"}

        errors = validate_definition(definition)

        assert any(e.field == "sections.0.style.density" for e in errors)

    def test_header_aspect_preset_accepted(self):
        """``header.aspect`` exists and accepts its enum.

        The field is what makes the Person reference rail's 4:5 key art
        AUTHORABLE instead of a per-type hardcode in the renderer. It had no
        coverage anywhere in this suite: deleting the whole ``aspect`` block from
        both byte-identical schema copies left ``tests/entities/`` fully green,
        while ``header`` is ``additionalProperties: false`` — so the removal would
        turn every definition authoring an aspect into a publish rejection with
        the frontend still reading the value.
        """
        definition = _valid_definition()
        definition["header"]["aspect"] = "4:5"

        assert validate_definition(definition) == []

    def test_header_aspect_outside_preset_enum_rejected(self):
        """The closed enum IS the no-raw-style enforcement — no raw ratio can be smuggled in.

        ``3:2`` is a plausible aspect and deliberately not a preset. If the enum
        were widened to ``type: string`` this row is what fails.
        """
        definition = _valid_definition()
        definition["header"]["aspect"] = "3:2"

        errors = validate_definition(definition)

        assert any(e.field == "header.aspect" and e.rule == "enum" for e in errors), (
            f"header.aspect must reject a non-preset ratio; got {errors}"
        )

    def test_unknown_top_level_field_rejected(self):
        """Closed shape: a definition cannot carry config the runtime ignores."""
        errors = validate_definition(_valid_definition(wizardAnswers={"archetype": "profile"}))
        assert any(e.rule == "additionalProperties" for e in errors)

    def test_invalid_scope_enum_fails(self):
        errors = validate_definition(_valid_definition(scope="global"))
        assert any(e.field == "scope" for e in errors)

    def test_placement_must_be_rail_or_group(self):
        definition = _valid_definition()
        definition["sections"][0]["placement"] = {"rail": True, "group": "grp-main"}

        errors = validate_definition(definition)

        assert any(e.field == "sections.0.placement" for e in errors)

    def test_page_size_over_platform_cap_fails(self):
        definition = _valid_definition()
        definition["sections"][1]["relationshipProfile"]["pageSize"] = 500

        errors = validate_definition(definition)

        assert any(e.field == "sections.1.relationshipProfile.pageSize" for e in errors)

    def test_help_text_only_on_help_block_sections(self):
        definition = _valid_definition()
        definition["sections"][0]["helpText"] = {"title": "Hi", "body": "Not a help block"}

        assert validate_definition(definition), "helpText on a non-help-block section must fail"

        help_section = {
            "id": "sec-help",
            "component": "help-block",
            "helpText": {"title": "Hi", "body": "A help block"},
        }
        definition = _valid_definition()
        definition["sections"].append(help_section)
        assert validate_definition(definition) == []

    def test_reserved_fields_parse_but_exist(self):
        """Reserved-not-evaluated fields are schema-legal."""
        definition = _valid_definition()
        definition["sections"][0]["visibilityRules"] = [{"field": "status", "eq": "active"}]
        definition["actions"][0]["confirmation"] = {"title": "Sure?"}
        definition["actions"][0]["parameterFormRef"] = "form-1"

        assert validate_definition(definition) == []

    def test_non_object_document_fails_at_root(self):
        errors = validate_definition(["not", "an", "object"])
        assert errors and errors[0].field == "definition"

    def test_errors_are_path_sorted_and_complete(self):
        """The full finding list comes back, not just the first."""
        definition = _valid_definition()
        del definition["schemaVersion"]
        definition["sections"][1]["component"] = "bogus"

        errors = validate_definition(definition)

        assert len(errors) >= 2


class TestSortKeys:
    """The VIEW#{entityTypeId}#… convention — one spelling for all five kinds."""

    def test_all_five_row_kinds(self):
        assert draft_sk("person") == "VIEW#person#DRAFT"
        assert version_sk("person", 3) == "VIEW#person#VERSION#3"
        assert active_sk("person") == "VIEW#person#ACTIVE"
        assert flags_sk("person") == "VIEW#person#FLAGS"
        assert wizard_sk("person") == "VIEW#person#WIZARD"


class TestScopeMapping:
    """Wire scope vocabulary ↔ store partition vocabulary."""

    def test_platform_maps_to_system_partition(self):
        assert partition_tenant_for_scope("platform", "tenant-1") == SYSTEM_PARTITION_TENANT_ID

    def test_tenant_maps_to_caller_tenant(self):
        assert partition_tenant_for_scope("tenant", "tenant-1") == "tenant-1"

    def test_invalid_scope_raises_entityview_007(self):
        with pytest.raises(InvalidScopeError) as exc_info:
            partition_tenant_for_scope("global", "tenant-1")
        assert exc_info.value.error_code == "ENTITYVIEW-007"

    def test_store_vocab_maps_back_to_wire_vocab(self):
        assert scope_for_partition("SYSTEM") == "platform"
        assert scope_for_partition("tenant-1") == "tenant"


class TestOccRules:
    def test_initial_revision_is_one(self):
        assert INITIAL_REVISION == 1

    def test_revision_increments_on_save(self):
        assert next_revision(1) == 2
        assert next_revision(41) == 42


class TestDraftRow:
    def test_row_shape_snake_case_with_verbatim_definition(self):
        definition = _valid_definition()
        row = build_draft_row(
            entity_type_id="person",
            scope="tenant",
            definition=definition,
            revision=1,
            actor="user-1",
            now="2026-08-09T00:00:00Z",
        )

        assert row["SK"] == "VIEW#person#DRAFT"
        assert row["row_kind"] == "DRAFT"
        assert row["entity_type_id"] == "person"
        assert row["scope"] == "tenant"
        assert row["schema_version"] == "1"
        assert row["revision"] == 1
        assert row["definition"] is definition  # verbatim — never re-cased
        assert row["created_by"] == "user-1"
        assert row["updated_by"] == "user-1"
        assert row["created_at"] == row["updated_at"] == "2026-08-09T00:00:00Z"
        assert "PK" not in row  # the repository stamps the tenant partition

    def test_update_preserves_creation_provenance(self):
        row = build_draft_row(
            entity_type_id="person",
            scope="tenant",
            definition=_valid_definition(),
            revision=2,
            actor="user-2",
            now="2026-08-10T00:00:00Z",
            created_by="user-1",
            created_at="2026-08-09T00:00:00Z",
        )

        assert row["created_by"] == "user-1"
        assert row["created_at"] == "2026-08-09T00:00:00Z"
        assert row["updated_by"] == "user-2"
        assert row["updated_at"] == "2026-08-10T00:00:00Z"


def test_bundled_schema_matches_contract():
    """The domain-bundled copy is byte-identical to the contracts artifact.

    The Lambda layer cannot read ``contracts/`` at runtime, so the domain
    bundles a copy (the auth-authorizer dual-copy pattern). Drift here means
    the validator and the frontend disagree about the definition shape.
    """
    contract = _REPO_ROOT / "contracts" / "entity-view-definition" / "view-definition.schema.json"
    bundled = _REPO_ROOT / "backend" / "src" / "entities" / "domain" / "view_definition_schema.json"
    assert contract.read_bytes() == bundled.read_bytes(), (
        "backend/src/entities/domain/view_definition_schema.json has drifted from "
        "contracts/entity-view-definition/view-definition.schema.json — edit the "
        "contract first, then copy it over"
    )
    # And the contract itself is a valid draft 2020-12 schema with an $id.
    schema = json.loads(contract.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "$id" in schema


class TestStoryRenderers:
    """``parts`` and ``proposals`` are relationship-list renderers (live-stories)."""

    @pytest.mark.parametrize(
        ("relationship_type", "renderer"),
        [("part-of-story", "parts"), ("possibly-same-story", "proposals")],
    )
    def test_both_are_in_the_renderer_enum(self, relationship_type, renderer):
        definition = _valid_definition(
            entityTypeId="story",
            sections=[
                {
                    "id": "sec-story",
                    "component": "relationship-list",
                    "placement": {"group": "grp-main", "zone": "a", "span": 2},
                    "relationshipProfile": {
                        "relationshipType": relationship_type,
                        "renderer": renderer,
                        "pageSize": 50,
                    },
                }
            ],
        )
        assert validate_definition(definition) == []

    def test_both_schema_copies_carry_them(self):
        for path in (
            _REPO_ROOT / "contracts" / "entity-view-definition" / "view-definition.schema.json",
            _REPO_ROOT / "backend" / "src" / "entities" / "domain" / "view_definition_schema.json",
        ):
            schema = json.loads(path.read_text(encoding="utf-8"))
            profile = schema["$defs"]["section"]["properties"]["relationshipProfile"]
            enum = profile["properties"]["renderer"]["enum"]
            assert {"parts", "proposals"} <= set(enum), path


class TestTheFactsStripSegmentBarAndTilesAreInTheContract:
    """The two new components and the `tiles` renderer pass the structural stage."""

    @pytest.mark.parametrize("component", ["facts-strip", "segment-bar"])
    def test_the_new_components_are_in_the_closed_enum(self, component):
        definition = _valid_definition()
        definition["sections"][0]["component"] = component

        assert validate_definition(definition) == []

    def test_tiles_is_an_accepted_renderer(self):
        definition = _valid_definition()
        definition["sections"] = [
            {
                "id": "related",
                "component": "relationship-list",
                "relationshipProfile": {"relationshipType": "performedIn", "renderer": "tiles"},
            }
        ]

        assert validate_definition(definition) == []

    def test_an_unknown_renderer_is_still_refused(self):
        definition = _valid_definition()
        definition["sections"] = [
            {
                "id": "related",
                "component": "relationship-list",
                "relationshipProfile": {"relationshipType": "performedIn", "renderer": "mosaic"},
            }
        ]

        fields = {e.field for e in validate_definition(definition)}

        assert "sections.0.relationshipProfile.renderer" in fields


class TestTableColumnsAreInTheContract:
    """`relationshipProfile.tableColumns`: each source takes the keys it reads, and no others."""

    @staticmethod
    def _with_columns(columns: list) -> dict:
        definition = _valid_definition()
        definition["sections"][1]["relationshipProfile"]["tableColumns"] = columns
        return definition

    def test_every_source_passes_in_its_own_shape(self):
        definition = self._with_columns(
            [
                {"source": "type"},
                {"source": "target", "fields": ["startTime", "startAt"], "label": "Start"},
                {"source": "edge", "fields": ["role"]},
                {"source": "length", "fields": ["startTime"], "endFields": ["endTime"]},
                {"source": "linked", "label": "Linked by"},
            ]
        )

        assert validate_definition(definition) == []

    @pytest.mark.parametrize(
        "column",
        [
            {"source": "poster"},
            {"source": "target"},
            {"source": "edge", "fields": []},
            {"source": "edge", "fields": ["role"], "endFields": ["note"]},
            {"source": "length", "fields": ["startTime"]},
            {"source": "type", "fields": ["name"]},
            {"source": "linked", "endFields": ["x"]},
            {"source": "target", "fields": ["a", "a"]},
            {"source": "target", "fields": ["a"], "width": 200},
            {"source": "target", "fields": ["a"], "label": ""},
            {"fields": ["a"]},
        ],
    )
    def test_a_column_in_the_wrong_shape_is_refused(self, column):
        assert validate_definition(self._with_columns([column])) != []

    def test_an_empty_list_and_a_thirteenth_column_are_refused(self):
        assert validate_definition(self._with_columns([])) != []
        assert validate_definition(self._with_columns([{"source": "type"}] * 13)) != []
