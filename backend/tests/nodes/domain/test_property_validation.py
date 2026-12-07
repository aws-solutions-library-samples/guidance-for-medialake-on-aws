"""Property-based tests for configuration validation round-trip.

Configuration validation round-trip — For any valid JSON Schema
and config dict, validate_config_against_schema returns valid:true iff config
satisfies all schema constraints.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.validation import validate_config_against_schema

# ---------------------------------------------------------------------------
# Hypothesis strategies — JSON Schema generation
# ---------------------------------------------------------------------------

# Primitive JSON Schema types and their Python value generators
_SCHEMA_TYPE_GENERATORS = {
    "string": st.text(min_size=0, max_size=50),
    "number": st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
    "boolean": st.booleans(),
    "integer": st.integers(min_value=-10000, max_value=10000),
}

# Property name strategy — simple lowercase identifiers
_prop_name = st.from_regex(r"[a-z][a-z0-9_]{0,9}", fullmatch=True)


@st.composite
def json_schema_with_valid_config(draw):
    """Generate a valid JSON Schema (type: object) and a config that satisfies it."""
    # Pick 1-5 property names
    prop_names = draw(st.lists(_prop_name, min_size=1, max_size=5, unique=True))

    properties = {}
    config = {}

    for name in prop_names:
        # Pick a type for this property
        schema_type = draw(st.sampled_from(["string", "number", "boolean", "integer"]))
        properties[name] = {"type": schema_type}
        # Generate a matching value
        config[name] = draw(_SCHEMA_TYPE_GENERATORS[schema_type])

    # Pick a subset of properties to be required (can be empty)
    required = draw(
        st.lists(st.sampled_from(prop_names), unique=True, min_size=0, max_size=len(prop_names))
    )

    schema = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required

    return schema, config


@st.composite
def json_schema_with_missing_required(draw):
    """Generate a schema with required fields and a config missing at least one."""
    # Pick 2-5 property names so we can require some and omit them
    prop_names = draw(st.lists(_prop_name, min_size=2, max_size=5, unique=True))

    properties = {}
    type_map = {}

    for name in prop_names:
        schema_type = draw(st.sampled_from(["string", "number", "boolean", "integer"]))
        properties[name] = {"type": schema_type}
        type_map[name] = schema_type

    # Require at least 1 field
    required = draw(
        st.lists(
            st.sampled_from(prop_names),
            unique=True,
            min_size=1,
            max_size=len(prop_names),
        )
    )

    # Build config that omits at least one required field
    omit_count = draw(st.integers(min_value=1, max_value=len(required)))
    omitted = set(required[:omit_count])

    config = {}
    for name in prop_names:
        if name not in omitted:
            config[name] = draw(_SCHEMA_TYPE_GENERATORS[type_map[name]])

    schema = {
        "type": "object",
        "properties": properties,
        "required": required,
    }

    return schema, config, omitted


@st.composite
def json_schema_with_wrong_type(draw):
    """Generate a schema and a config where at least one field has the wrong type."""
    prop_names = draw(st.lists(_prop_name, min_size=1, max_size=5, unique=True))

    properties = {}
    type_map = {}

    for name in prop_names:
        schema_type = draw(st.sampled_from(["string", "number", "boolean", "integer"]))
        properties[name] = {"type": schema_type}
        type_map[name] = schema_type

    # Pick one field to give the wrong type value
    wrong_field = draw(st.sampled_from(prop_names))
    correct_type = type_map[wrong_field]

    # Map each type to a generator that produces a DIFFERENT type value
    _wrong_type_generators = {
        "string": st.integers(min_value=-100, max_value=100),
        "number": st.text(min_size=1, max_size=10),
        "boolean": st.text(min_size=1, max_size=10),
        "integer": st.text(min_size=1, max_size=10),
    }

    config = {}
    for name in prop_names:
        if name == wrong_field:
            config[name] = draw(_wrong_type_generators[correct_type])
        else:
            config[name] = draw(_SCHEMA_TYPE_GENERATORS[type_map[name]])

    # Require all fields so the wrong-type field is definitely checked
    schema = {
        "type": "object",
        "properties": properties,
        "required": prop_names,
    }

    return schema, config, wrong_field


# ---------------------------------------------------------------------------
# Valid config → valid=True
# ---------------------------------------------------------------------------


class TestValidConfigReturnsTrue:
    """For any valid JSON Schema and config satisfying it, validation returns valid=True."""

    @settings(max_examples=100)
    @given(data=json_schema_with_valid_config())
    def test_valid_config_returns_valid_true(self, data):
        schema, config = data
        result = validate_config_against_schema(config, schema)
        assert result.valid is True, (
            f"Expected valid=True for config={config} against schema={schema}, "
            f"but got errors: {[e.model_dump() for e in result.errors]}"
        )
        assert result.errors == []


# ---------------------------------------------------------------------------
# Missing required fields → valid=False with REQUIRED code
# ---------------------------------------------------------------------------


class TestMissingRequiredFieldsReturnsFalse:
    """For any schema with required fields and a config missing them,
    validation returns valid=False with REQUIRED error codes.

    """

    @settings(max_examples=100)
    @given(data=json_schema_with_missing_required())
    def test_missing_required_returns_invalid(self, data):
        schema, config, omitted = data
        result = validate_config_against_schema(config, schema)
        assert result.valid is False, (
            f"Expected valid=False when required fields {omitted} are missing"
        )

    @settings(max_examples=100)
    @given(data=json_schema_with_missing_required())
    def test_missing_required_has_required_error_code(self, data):
        schema, config, omitted = data
        result = validate_config_against_schema(config, schema)
        error_codes = {e.code for e in result.errors}
        assert "REQUIRED" in error_codes, (
            f"Expected REQUIRED error code when fields {omitted} are missing, "
            f"got codes: {error_codes}"
        )


# ---------------------------------------------------------------------------
# Wrong type → valid=False with INVALID_TYPE code
# ---------------------------------------------------------------------------


class TestWrongTypeReturnsFalse:
    """For any schema and config where a field has the wrong type,
    validation returns valid=False with INVALID_TYPE error code.

    """

    @settings(max_examples=100)
    @given(data=json_schema_with_wrong_type())
    def test_wrong_type_returns_invalid(self, data):
        schema, config, wrong_field = data
        result = validate_config_against_schema(config, schema)
        assert result.valid is False, (
            f"Expected valid=False when field '{wrong_field}' has wrong type"
        )

    @settings(max_examples=100)
    @given(data=json_schema_with_wrong_type())
    def test_wrong_type_has_invalid_type_error_code(self, data):
        schema, config, wrong_field = data
        result = validate_config_against_schema(config, schema)
        error_codes = {e.code for e in result.errors}
        assert "INVALID_TYPE" in error_codes, (
            f"Expected INVALID_TYPE error code for field '{wrong_field}', got codes: {error_codes}"
        )


# ---------------------------------------------------------------------------
# Error structure — every error has field, message, code
# ---------------------------------------------------------------------------


class TestErrorStructure:
    """For any failing validation, each error has field, message, and code."""

    @settings(max_examples=50)
    @given(data=json_schema_with_missing_required())
    def test_errors_have_required_fields(self, data):
        schema, config, _ = data
        result = validate_config_against_schema(config, schema)
        for error in result.errors:
            assert error.field, f"Error missing 'field': {error}"
            assert error.message, f"Error missing 'message': {error}"
            assert error.code, f"Error missing 'code': {error}"

    @settings(max_examples=50)
    @given(data=json_schema_with_wrong_type())
    def test_wrong_type_errors_have_field_path(self, data):
        schema, config, wrong_field = data
        result = validate_config_against_schema(config, schema)
        # At least one error should reference the wrong field
        error_fields = {e.field for e in result.errors}
        assert wrong_field in error_fields, (
            f"Expected error for field '{wrong_field}', got fields: {error_fields}"
        )
