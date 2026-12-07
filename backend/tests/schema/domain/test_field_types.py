"""Unit tests for the Schema Service field-type system.

- 8.1: Allowed field types (string, number, boolean, date, datetime, enum,
       array, object, reference, timecode, timerange, boundingBox, geoPoint).
- 8.2: FieldDefinition attributes including access (accepted, not enforced).
- 8.3: reference = typed data pointer {targetSchema, targetField}.
- 8.4: timecode = OTIO RationalTime + rateNum/rateDen/dropFrame/anchor,
       derived seconds/ms.
- 8.5: timerange = OTIO TimeRange {start_time, duration}, derived startMs/endMs.
- 8.6: boundingBox = normalized {x, y, w, h} in [0,1].
- 8.7: Invalid temporal/spatial config → 422 SCHEMA-027 (reused for geoPoint).
- GeoPoint = geo-classified field type; GEO_FIELD_TYPES /
       is_geo_field_type are the single source of truth for map bindings and
       the wizard location signal.
- 2.3: Field name regex (camelCase ^[a-z][a-zA-Z0-9]*$), displayName required.
- 2.4: 200-field cap (SCHEMA-011), object depth ≤ 5 (SCHEMA-012),
       field name collision (SCHEMA-005).
"""

from __future__ import annotations

import pytest

from schema.domain.errors import (
    FieldNameCollisionError,
    InvalidTemporalSpatialConfigError,
    MaxFieldsExceededError,
    ObjectDepthExceededError,
    SchemaValidationError,
)
from schema.domain.field_types import (
    ALLOWED_FIELD_TYPES,
    FIELD_NAME_PATTERN,
    GEO_FIELD_TYPES,
    derive_timecode_ms,
    is_geo_field_type,
    validate_bounding_box_constraints,
    validate_field,
    validate_field_name,
    validate_fields,
    validate_geo_point_constraints,
    validate_object_depth,
    validate_reference_constraints,
    validate_timecode_constraints,
    validate_timerange_constraints,
    validate_type_constraints,
)

# ---------------------------------------------------------------------------
# Field type registry
# ---------------------------------------------------------------------------


class TestAllowedFieldTypes:
    def test_contains_all_documented_types(self) -> None:
        """Pinned VERBATIM, and the list is the ``FieldType`` enum in
        ``docs/api/schema.yaml``. A later fix added ``text``, ``integer`` and
        ``openMap``: they were in the contract, in ``mapping_generator._PHYSICAL_TYPE``
        and in the frontend palette, and absent only here — so this set was the gate
        refusing types the rest of the system already handled, ``openMap`` (the whole of
        the extension slots) included. See
        ``test_field_types_match_the_frozen_contract`` for the derived comparison; this
        one stays verbatim so a widening is a deliberate edit in two places."""
        expected = {
            "string",
            "text",
            "number",
            "integer",
            "boolean",
            "date",
            "datetime",
            "enum",
            "array",
            "object",
            "openMap",
            "reference",
            "timecode",
            "timerange",
            "boundingBox",
            "geoPoint",
        }
        assert expected == ALLOWED_FIELD_TYPES

    def test_is_frozenset(self) -> None:
        assert isinstance(ALLOWED_FIELD_TYPES, frozenset)


# ---------------------------------------------------------------------------
# Field name validation
# ---------------------------------------------------------------------------


class TestFieldNameValidation:
    @pytest.mark.parametrize(
        "name",
        [
            "title",
            "displayName",
            "createdAt",
            "fieldId",
            "a",
            "myField123",
            "x",
        ],
    )
    def test_valid_camel_case_names(self, name: str) -> None:
        validate_field_name(name)  # Should not raise

    @pytest.mark.parametrize(
        "name,reason",
        [
            ("Title", "starts with uppercase"),
            ("my_field", "contains underscore"),
            ("123field", "starts with digit"),
            ("my-field", "contains hyphen"),
            ("field name", "contains space"),
            ("", "empty string"),
            ("_private", "starts with underscore"),
            ("ALLCAPS", "all uppercase"),
        ],
    )
    def test_invalid_names_raise(self, name: str, reason: str) -> None:
        with pytest.raises(SchemaValidationError):
            validate_field_name(name)

    def test_regex_pattern_matches_spec(self) -> None:
        assert FIELD_NAME_PATTERN.pattern == r"^[a-z][a-zA-Z0-9]*$"


# ---------------------------------------------------------------------------
# Single field validation
# ---------------------------------------------------------------------------


class TestValidateField:
    def test_valid_string_field(self) -> None:
        field = {
            "name": "title",
            "displayName": "Title",
            "type": "string",
        }
        validate_field(field)  # Should not raise

    def test_valid_field_with_access_attribute(self) -> None:
        """access attribute is accepted without enforcement (Req 8.2)."""
        field = {
            "name": "sensitiveData",
            "displayName": "Sensitive Data",
            "type": "string",
            "access": {"read": ["admin"], "write": ["admin"]},
        }
        validate_field(field)  # Should not raise

    def test_missing_name_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="name"):
            validate_field({"displayName": "X", "type": "string"})

    def test_missing_display_name_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="displayName"):
            validate_field({"name": "title", "type": "string"})

    def test_empty_display_name_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="displayName"):
            validate_field({"name": "title", "displayName": "", "type": "string"})

    def test_invalid_type_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="invalid type"):
            validate_field({"name": "title", "displayName": "Title", "type": "invalid"})

    def test_invalid_name_format_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            validate_field({"name": "my_field", "displayName": "My Field", "type": "string"})

    @pytest.mark.parametrize("field_type", sorted(ALLOWED_FIELD_TYPES))
    def test_all_allowed_types_accepted(self, field_type: str) -> None:
        """Every documented type is accepted (types requiring constraints are skipped)."""
        field: dict = {
            "name": "testField",
            "displayName": "Test Field",
            "type": field_type,
        }
        # Add required constraints for types that need them
        if field_type == "timecode":
            field["constraints"] = {"value": 0, "rate": 24.0}
        elif field_type == "timerange":
            field["constraints"] = {
                "start_time": {"value": 0, "rate": 24.0},
                "duration": {"value": 24, "rate": 24.0},
            }
        elif field_type == "boundingBox":
            field["constraints"] = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        elif field_type == "reference":
            field["constraints"] = {
                "targetSchema": "sch-abc",
                "targetField": "assetId",
            }
        validate_field(field)  # Should not raise

    def test_field_must_be_dict(self) -> None:
        with pytest.raises(SchemaValidationError, match="must be a dict"):
            validate_field("not a dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Multi-field validation
# ---------------------------------------------------------------------------


class TestValidateFields:
    def test_valid_field_list(self) -> None:
        fields = [
            {"name": "title", "displayName": "Title", "type": "string"},
            {"name": "count", "displayName": "Count", "type": "number"},
        ]
        validate_fields(fields)  # Should not raise

    def test_200_field_cap_schema_011(self) -> None:
        fields = [
            {"name": f"field{i}", "displayName": f"Field {i}", "type": "string"} for i in range(201)
        ]
        with pytest.raises(MaxFieldsExceededError):
            validate_fields(fields)

    def test_exactly_200_fields_accepted(self) -> None:
        fields = [
            {"name": f"field{i}", "displayName": f"Field {i}", "type": "string"} for i in range(200)
        ]
        validate_fields(fields)  # Should not raise

    def test_field_name_collision_schema_005(self) -> None:
        fields = [
            {"name": "title", "displayName": "Title", "type": "string"},
            {"name": "title", "displayName": "Title 2", "type": "number"},
        ]
        with pytest.raises(FieldNameCollisionError):
            validate_fields(fields)

    def test_fields_must_be_list(self) -> None:
        with pytest.raises(SchemaValidationError, match="must be a list"):
            validate_fields("not a list")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Object depth validation
# ---------------------------------------------------------------------------


class TestObjectDepthValidation:
    """(SCHEMA-012)"""

    def test_flat_object_passes(self) -> None:
        fields = [
            {
                "name": "metadata",
                "displayName": "Metadata",
                "type": "object",
                "constraints": {
                    "fields": [
                        {"name": "key", "displayName": "Key", "type": "string"},
                    ]
                },
            }
        ]
        validate_object_depth(fields)  # Should not raise

    def test_depth_5_accepted(self) -> None:
        """Exactly depth 5 nesting is allowed."""
        # Build 5-deep nesting
        innermost = [{"name": "leaf", "displayName": "Leaf", "type": "string"}]
        current = innermost
        for i in range(5):
            current = [
                {
                    "name": f"level{4 - i}",
                    "displayName": f"Level {4 - i}",
                    "type": "object",
                    "constraints": {"fields": current},
                }
            ]
        validate_object_depth(current)  # Should not raise

    def test_depth_exceeds_5_raises_schema_012(self) -> None:
        """Depth > 5 raises ObjectDepthExceededError."""
        innermost = [{"name": "leaf", "displayName": "Leaf", "type": "string"}]
        current = innermost
        for i in range(6):
            current = [
                {
                    "name": f"level{5 - i}",
                    "displayName": f"Level {5 - i}",
                    "type": "object",
                    "constraints": {"fields": current},
                }
            ]
        with pytest.raises(ObjectDepthExceededError):
            validate_object_depth(current)

    def test_non_object_types_have_no_depth(self) -> None:
        fields = [
            {"name": "title", "displayName": "Title", "type": "string"},
            {"name": "count", "displayName": "Count", "type": "number"},
        ]
        validate_object_depth(fields)  # Should not raise


# ---------------------------------------------------------------------------
# Timecode validation (OTIO RationalTime)
# ---------------------------------------------------------------------------


class TestTimecodeValidation:
    def test_valid_24fps_timecode(self) -> None:
        constraints = {"value": 48, "rate": 24.0}
        validate_timecode_constraints(constraints)  # Should not raise

    def test_valid_48khz_audio_timecode(self) -> None:
        constraints = {"value": 96000, "rate": 48000.0}
        validate_timecode_constraints(constraints)  # Should not raise

    def test_valid_with_optional_fields(self) -> None:
        constraints = {
            "value": 30,
            "rate": 29.97,
            "rateNum": 30000,
            "rateDen": 1001,
            "dropFrame": True,
            "anchor": "wall_clock",
        }
        validate_timecode_constraints(constraints)  # Should not raise

    def test_declaring_only_a_rate_is_accepted(self) -> None:
        """A field CAN say "my timecodes are at 24 fps". It cannot say which frame.

        ``value`` is a frame index — instance data — and the only caller of this validator
        is ``validate_field``, which is handed a field *definition*. Demanding ``value``
        made ``timecode`` unsatisfiable by every possible declaration, including the
        platform's own ``timecodeStart``.
        """
        validate_timecode_constraints({"rate": 24.0})

    def test_no_member_is_demanded_at_all(self) -> None:
        """The rate of a timecode is a property of the media, not of the field, so there is
        nothing a timecode declaration MUST state."""
        validate_timecode_constraints({})

    def test_zero_rate_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 48, "rate": 0})

    def test_negative_rate_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 48, "rate": -24.0})

    def test_a_fractional_value_is_accepted(self) -> None:
        """``RationalTime.value`` is a double. This asserted int-only, which is the same slip
        the timerange member validator already carries a note about: "a cue at 0.7s on a
        rate-1 timebase is ordinary"."""
        validate_timecode_constraints({"value": 48.5, "rate": 24.0})

    def test_a_non_numeric_value_raises_schema_027(self) -> None:
        """Optional does not mean unchecked — a declared member is still validated."""
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": "48", "rate": 24.0})

    def test_a_boolean_value_raises_schema_027(self) -> None:
        """``bool`` is an ``int`` in Python; excluded explicitly or ``True`` reads as frame 1."""
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": True, "rate": 24.0})

    def test_invalid_rate_num_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 30, "rate": 29.97, "rateNum": -1})

    def test_invalid_rate_den_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 30, "rate": 29.97, "rateDen": 0})

    def test_invalid_drop_frame_type_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 30, "rate": 29.97, "dropFrame": "yes"})

    def test_invalid_anchor_type_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints({"value": 30, "rate": 29.97, "anchor": 123})

    def test_not_a_dict_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timecode_constraints("not a dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Timecode derived values (worked examples)
# ---------------------------------------------------------------------------


class TestDeriveTimecodeMs:
    """Worked examples from the spec."""

    def test_24fps_value_48_gives_2000ms(self) -> None:
        """24fps timecode: value=48, rate=24.0 → seconds=2.0, ms=2000.0"""
        ms = derive_timecode_ms(value=48, rate=24.0)
        assert ms == 2000.0

    def test_48khz_audio_value_96000_gives_2000ms(self) -> None:
        """48kHz audio: value=96000, rate=48000.0 → seconds=2.0, ms=2000.0"""
        ms = derive_timecode_ms(value=96000, rate=48000.0)
        assert ms == 2000.0

    def test_29_97fps_ntsc_value_30_gives_approx_1001ms(self) -> None:
        """29.97fps (NTSC): value=30, rate=29.97 → seconds≈1.001, ms≈1001.0"""
        ms = derive_timecode_ms(value=30, rate=29.97)
        assert abs(ms - 1001.0) < 0.1

    def test_zero_value_gives_zero_ms(self) -> None:
        ms = derive_timecode_ms(value=0, rate=24.0)
        assert ms == 0.0


# ---------------------------------------------------------------------------
# Timerange validation (OTIO TimeRange)
# ---------------------------------------------------------------------------


class TestTimerangeValidation:
    def test_valid_timerange(self) -> None:
        constraints = {
            "start_time": {"value": 24, "rate": 24.0},
            "duration": {"value": 48, "rate": 24.0},
        }
        validate_timerange_constraints(constraints)  # Should not raise

    def test_missing_start_time_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints({"duration": {"value": 48, "rate": 24.0}})

    def test_missing_duration_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints({"start_time": {"value": 24, "rate": 24.0}})

    def test_invalid_start_time_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints(
                {
                    "start_time": {"value": 24, "rate": -1.0},
                    "duration": {"value": 48, "rate": 24.0},
                }
            )

    def test_invalid_duration_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints(
                {
                    "start_time": {"value": 24, "rate": 24.0},
                    "duration": {"value": "bad", "rate": 24.0},
                }
            )

    def test_not_a_dict_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints("not a dict")  # type: ignore[arg-type]

    def test_start_time_not_a_dict_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_timerange_constraints(
                {"start_time": "bad", "duration": {"value": 48, "rate": 24.0}}
            )


class TestTimerangeDerivedValues:
    """Timerange derived startMs/endMs."""

    def test_timerange_derived_start_end_ms(self) -> None:
        """start_time={value=24, rate=24}, duration={value=48, rate=24}
        → startMs=1000.0, endMs=3000.0"""
        start_ms = derive_timecode_ms(value=24, rate=24.0)
        duration_ms = derive_timecode_ms(value=48, rate=24.0)
        end_ms = start_ms + duration_ms

        assert start_ms == 1000.0
        assert end_ms == 3000.0


# ---------------------------------------------------------------------------
# BoundingBox validation
# ---------------------------------------------------------------------------


class TestBoundingBoxValidation:
    def test_valid_bounding_box(self) -> None:
        constraints = {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3}
        validate_bounding_box_constraints(constraints)  # Should not raise

    def test_valid_boundary_values(self) -> None:
        """Exact 0 and 1 are valid."""
        constraints = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        validate_bounding_box_constraints(constraints)  # Should not raise

    def test_missing_x_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'x'"):
            validate_bounding_box_constraints({"y": 0.2, "w": 0.5, "h": 0.3})

    def test_missing_y_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'y'"):
            validate_bounding_box_constraints({"x": 0.1, "w": 0.5, "h": 0.3})

    def test_missing_w_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'w'"):
            validate_bounding_box_constraints({"x": 0.1, "y": 0.2, "h": 0.3})

    def test_missing_h_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'h'"):
            validate_bounding_box_constraints({"x": 0.1, "y": 0.2, "w": 0.5})

    @pytest.mark.parametrize("key", ["x", "y", "w", "h"])
    def test_value_below_zero_raises_schema_027(self, key: str) -> None:
        constraints = {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3}
        constraints[key] = -0.1
        with pytest.raises(InvalidTemporalSpatialConfigError, match=key):
            validate_bounding_box_constraints(constraints)

    @pytest.mark.parametrize("key", ["x", "y", "w", "h"])
    def test_value_above_one_raises_schema_027(self, key: str) -> None:
        constraints = {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3}
        constraints[key] = 1.1
        with pytest.raises(InvalidTemporalSpatialConfigError, match=key):
            validate_bounding_box_constraints(constraints)

    def test_non_numeric_value_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_bounding_box_constraints({"x": "bad", "y": 0.2, "w": 0.5, "h": 0.3})

    def test_not_a_dict_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_bounding_box_constraints("not a dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# geoPoint classification + validation
# ---------------------------------------------------------------------------


class TestGeoFieldClassification:
    """The single source of truth consumed by map bindings + the view wizard.

    for the shape decision.
    """

    def test_geo_point_is_an_allowed_field_type(self) -> None:
        assert "geoPoint" in ALLOWED_FIELD_TYPES

    def test_geo_field_types_is_a_frozenset_of_geo_point_only(self) -> None:
        # Vocabulary is deliberately minimal — no speculative geoShape/polygon.
        expected = frozenset({"geoPoint"})
        assert isinstance(GEO_FIELD_TYPES, frozenset)
        assert expected == GEO_FIELD_TYPES

    def test_geo_field_types_is_a_subset_of_allowed_types(self) -> None:
        assert GEO_FIELD_TYPES <= ALLOWED_FIELD_TYPES

    def test_is_geo_field_type_true_for_geo_point(self) -> None:
        assert is_geo_field_type("geoPoint") is True

    @pytest.mark.parametrize(
        "field_type",
        sorted(ALLOWED_FIELD_TYPES - GEO_FIELD_TYPES),
    )
    def test_is_geo_field_type_false_for_every_non_geo_type(self, field_type: str) -> None:
        assert is_geo_field_type(field_type) is False

    def test_is_geo_field_type_false_for_unknown_and_none(self) -> None:
        assert is_geo_field_type("geopoint") is False  # case-sensitive vocabulary
        assert is_geo_field_type("location") is False
        assert is_geo_field_type(None) is False


class TestGeoPointValidation:
    """Validates: geoPoint validation (SCHEMA-027 reuse)."""

    def test_empty_constraints_pass(self) -> None:
        """Both members are optional — the TYPE carries the classification."""
        validate_geo_point_constraints({})  # Should not raise

    def test_valid_coordinate(self) -> None:
        validate_geo_point_constraints({"lat": 45.5019, "lon": -73.5674})

    def test_integer_coordinates_pass(self) -> None:
        validate_geo_point_constraints({"lat": 0, "lon": 0})

    @pytest.mark.parametrize(
        "constraints",
        [
            {"lat": -90, "lon": -180},
            {"lat": 90, "lon": 180},
        ],
    )
    def test_boundary_values_pass(self, constraints: dict) -> None:
        validate_geo_point_constraints(constraints)

    def test_lat_only_passes(self) -> None:
        validate_geo_point_constraints({"lat": 12.5})

    def test_lon_only_passes(self) -> None:
        validate_geo_point_constraints({"lon": 12.5})

    def test_unknown_keys_ignored(self) -> None:
        """Mirrors boundingBox leniency — only known members are read."""
        validate_geo_point_constraints({"lat": 1.0, "lon": 2.0, "altitude": 500, "srid": 4326})

    @pytest.mark.parametrize("value", [-90.1, 90.1, 1000])
    def test_lat_out_of_range_raises_schema_027(self, value: float) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'lat'"):
            validate_geo_point_constraints({"lat": value, "lon": 0.0})

    @pytest.mark.parametrize("value", [-180.1, 180.1, 1000])
    def test_lon_out_of_range_raises_schema_027(self, value: float) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="'lon'"):
            validate_geo_point_constraints({"lat": 0.0, "lon": value})

    @pytest.mark.parametrize("key", ["lat", "lon"])
    def test_non_numeric_raises_schema_027(self, key: str) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match=key):
            validate_geo_point_constraints({key: "45.5"})

    @pytest.mark.parametrize("key", ["lat", "lon"])
    def test_bool_rejected_schema_027(self, key: str) -> None:
        """``isinstance(True, int)`` is True — bools must not slip through."""
        with pytest.raises(InvalidTemporalSpatialConfigError, match=key):
            validate_geo_point_constraints({key: True})

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_rejected_schema_027(self, value: float) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError, match="finite"):
            validate_geo_point_constraints({"lat": value})

    def test_not_a_dict_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_geo_point_constraints("not a dict")  # type: ignore[arg-type]

    def test_error_carries_schema_027_code(self) -> None:
        """SCHEMA-027 is REUSED for geo — no new error code was minted."""
        with pytest.raises(InvalidTemporalSpatialConfigError) as exc_info:
            validate_geo_point_constraints({"lat": 91.0})
        assert exc_info.value.error_code == "SCHEMA-027"


# ---------------------------------------------------------------------------
# Reference validation
# ---------------------------------------------------------------------------


class TestReferenceValidation:
    def test_valid_reference(self) -> None:
        constraints = {"targetSchema": "sch-abc123", "targetField": "assetId"}
        validate_reference_constraints(constraints)  # Should not raise

    def test_missing_target_schema_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="targetSchema"):
            validate_reference_constraints({"targetField": "assetId"})

    def test_missing_target_field_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="targetField"):
            validate_reference_constraints({"targetSchema": "sch-abc123"})

    def test_empty_target_schema_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="targetSchema"):
            validate_reference_constraints({"targetSchema": "", "targetField": "assetId"})

    def test_empty_target_field_raises(self) -> None:
        with pytest.raises(SchemaValidationError, match="targetField"):
            validate_reference_constraints({"targetSchema": "sch-abc123", "targetField": ""})

    def test_not_a_dict_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            validate_reference_constraints("not a dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Type-specific constraint router
# ---------------------------------------------------------------------------


class TestValidateTypeConstraints:
    def test_timecode_without_constraints_passes(self) -> None:
        """Constraints are only demandable when a declaration can supply them."""
        validate_type_constraints("timecode", None)

    def test_timerange_without_constraints_passes(self) -> None:
        """A timerange's ``start_time``/``duration`` are an actual span — instance data."""
        validate_type_constraints("timerange", None)

    def test_reference_without_constraints_still_raises(self) -> None:
        """The counterexample, and the reason this is not a blanket relaxation: a reference's
        ``{targetSchema, targetField}`` IS declaration data, and a reference pointing nowhere
        is meaningless, so it stays mandatory."""
        with pytest.raises(SchemaValidationError):
            validate_type_constraints("reference", None)

    def test_bounding_box_without_constraints_raises_schema_027(self) -> None:
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_type_constraints("boundingBox", None)

    def test_reference_without_constraints_raises(self) -> None:
        with pytest.raises(SchemaValidationError):
            validate_type_constraints("reference", None)

    def test_string_without_constraints_passes(self) -> None:
        validate_type_constraints("string", None)  # Should not raise

    def test_a_registered_type_may_have_optional_constraints(self, monkeypatch) -> None:
        """A validator whose constraints are optional must be able to pass through.

        The mandatory-constraint set is listed explicitly rather than derived from
        ``_TYPE_VALIDATORS``, and this is the reason: deriving it would make every
        future registered type mandatory by accident, and the failure would look
        like a schema rejecting valid input.
        """
        from domain import field_types

        monkeypatch.setitem(field_types._TYPE_VALIDATORS, "optionalish", lambda _c: None)
        validate_type_constraints("optionalish", None)  # Should not raise

    def test_a_registered_type_with_optional_constraints_still_validates_them(
        self, monkeypatch
    ) -> None:
        from domain import field_types

        seen: list[dict] = []
        monkeypatch.setitem(field_types._TYPE_VALIDATORS, "optionalish", seen.append)
        validate_type_constraints("optionalish", {"a": 1})
        assert seen == [{"a": 1}]

    def test_number_without_constraints_passes(self) -> None:
        validate_type_constraints("number", None)  # Should not raise

    def test_string_with_constraints_passes(self) -> None:
        """String type accepts constraints without validation."""
        validate_type_constraints("string", {"maxLength": 100})  # Should not raise

    def test_timecode_valid_constraints_pass(self) -> None:
        validate_type_constraints("timecode", {"value": 48, "rate": 24.0})

    def test_bounding_box_valid_constraints_pass(self) -> None:
        validate_type_constraints("boundingBox", {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0})

    def test_geo_point_without_constraints_passes(self) -> None:
        """Unlike its spatial sibling, geoPoint does NOT require constraints —
        the type alone is the geo classification."""
        validate_type_constraints("geoPoint", None)  # Should not raise

    def test_geo_point_valid_constraints_pass(self) -> None:
        validate_type_constraints("geoPoint", {"lat": 45.5, "lon": -73.6})

    def test_geo_point_invalid_constraints_dispatch_to_validator(self) -> None:
        """Dispatch pin: an out-of-range coordinate surfaces SCHEMA-027 through
        the router, not just through a direct validator call."""
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_type_constraints("geoPoint", {"lat": 120.0})


# ---------------------------------------------------------------------------
# Integration: validate_field with temporal/spatial types
# ---------------------------------------------------------------------------


class TestValidateFieldWithTemporalTypes:
    """Integration tests: validate_field routes to type-specific validators."""

    def test_timecode_field_valid(self) -> None:
        field = {
            "name": "inPoint",
            "displayName": "In Point",
            "type": "timecode",
            "constraints": {"value": 48, "rate": 24.0},
        }
        validate_field(field)  # Should not raise

    def test_timecode_field_without_constraints_is_accepted(self) -> None:
        """ "This asset has an in point" is a complete declaration. It was refused, which is
        why the platform catalog shipped ``timecodeStart`` outside this gate entirely."""
        validate_field({"name": "inPoint", "displayName": "In Point", "type": "timecode"})

    def test_timerange_field_valid(self) -> None:
        field = {
            "name": "segment",
            "displayName": "Segment",
            "type": "timerange",
            "constraints": {
                "start_time": {"value": 24, "rate": 24.0},
                "duration": {"value": 48, "rate": 24.0},
            },
        }
        validate_field(field)  # Should not raise

    def test_bounding_box_field_valid(self) -> None:
        field = {
            "name": "faceRegion",
            "displayName": "Face Region",
            "type": "boundingBox",
            "constraints": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
        }
        validate_field(field)  # Should not raise

    def test_geo_point_field_valid(self) -> None:
        field = {
            "name": "shootLocation",
            "displayName": "Shoot Location",
            "type": "geoPoint",
            "constraints": {"lat": 45.5019, "lon": -73.5674},
        }
        validate_field(field)  # Should not raise

    def test_geo_point_field_without_constraints_valid(self) -> None:
        field = {
            "name": "shootLocation",
            "displayName": "Shoot Location",
            "type": "geoPoint",
        }
        validate_field(field)  # Should not raise

    def test_geo_point_field_invalid_constraints_raises_schema_027(self) -> None:
        field = {
            "name": "shootLocation",
            "displayName": "Shoot Location",
            "type": "geoPoint",
            "constraints": {"lat": 45.5019, "lon": -200.0},
        }
        with pytest.raises(InvalidTemporalSpatialConfigError):
            validate_field(field)

    def test_reference_field_valid(self) -> None:
        field = {
            "name": "relatedAsset",
            "displayName": "Related Asset",
            "type": "reference",
            "constraints": {
                "targetSchema": "sch-video",
                "targetField": "assetId",
            },
        }
        validate_field(field)  # Should not raise

    def test_field_with_access_no_enforcement(self) -> None:
        """access attribute is accepted and not enforced (Req 8.2)."""
        field = {
            "name": "classified",
            "displayName": "Classified",
            "type": "string",
            "access": {"read": ["admin", "editor"], "write": ["admin"]},
        }
        validate_field(field)  # Should not raise — access accepted, not validated
