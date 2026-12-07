"""Unit tests for domain validation — validate_config_against_schema.

Tests all error codes, valid/invalid configs, and multi-error scenarios.

"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.validation import validate_config_against_schema

# ---------------------------------------------------------------------------
# Shared schema fixtures
# ---------------------------------------------------------------------------

_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 10, "pattern": "^[a-z]+$"},
        "count": {"type": "integer", "minimum": 1, "maximum": 100},
        "mode": {"type": "string", "enum": ["fast", "slow"]},
        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
    },
    "required": ["name", "count"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# 1. Valid config returns valid=True with empty errors
# ---------------------------------------------------------------------------


class TestValidConfig:
    """Valid config returns valid=True."""

    def test_valid_config_returns_valid_true(self):
        config = {"name": "hello", "count": 5}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is True
        assert result.errors == []

    def test_valid_config_with_optional_fields(self):
        config = {"name": "abc", "count": 50, "mode": "fast", "tags": ["a", "b"]}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is True
        assert result.errors == []


# ---------------------------------------------------------------------------
# 2. Missing required field returns REQUIRED
# ---------------------------------------------------------------------------


class TestRequiredError:
    """REQUIRED error code."""

    def test_missing_required_field(self):
        config = {"count": 5}  # missing "name"
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        errors_by_code = {e.code for e in result.errors}
        assert "REQUIRED" in errors_by_code

    def test_missing_all_required_fields(self):
        config = {}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        required_errors = [e for e in result.errors if e.code == "REQUIRED"]
        assert len(required_errors) >= 2


# ---------------------------------------------------------------------------
# 3. Out-of-range value returns OUT_OF_RANGE
# ---------------------------------------------------------------------------


class TestOutOfRangeError:
    """OUT_OF_RANGE error code."""

    def test_number_below_minimum(self):
        config = {"name": "hello", "count": 0}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "OUT_OF_RANGE" in codes

    def test_number_above_maximum(self):
        config = {"name": "hello", "count": 101}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "OUT_OF_RANGE" in codes


# ---------------------------------------------------------------------------
# 4. Invalid option (enum mismatch) returns INVALID_OPTION
# ---------------------------------------------------------------------------


class TestInvalidOptionError:
    """INVALID_OPTION error code."""

    def test_enum_mismatch(self):
        config = {"name": "hello", "count": 5, "mode": "turbo"}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "INVALID_OPTION" in codes


# ---------------------------------------------------------------------------
# 5. Pattern mismatch returns PATTERN_MISMATCH
# ---------------------------------------------------------------------------


class TestPatternMismatchError:
    """PATTERN_MISMATCH error code."""

    def test_pattern_mismatch(self):
        config = {"name": "HELLO123", "count": 5}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "PATTERN_MISMATCH" in codes


# ---------------------------------------------------------------------------
# 6. Unknown field (additionalProperties=false) returns UNKNOWN_FIELD
# ---------------------------------------------------------------------------


class TestUnknownFieldError:
    """UNKNOWN_FIELD error code."""

    def test_additional_property_rejected(self):
        config = {"name": "hello", "count": 5, "extra": "nope"}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "UNKNOWN_FIELD" in codes


# ---------------------------------------------------------------------------
# 7. Too long string (maxLength exceeded) returns TOO_LONG
# ---------------------------------------------------------------------------


class TestTooLongError:
    """TOO_LONG error code."""

    def test_string_exceeds_max_length(self):
        config = {"name": "abcdefghijk", "count": 5}  # 11 chars, max is 10
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "TOO_LONG" in codes


# ---------------------------------------------------------------------------
# 8. Invalid type returns INVALID_TYPE
# ---------------------------------------------------------------------------


class TestInvalidTypeError:
    """INVALID_TYPE error code."""

    def test_wrong_type(self):
        config = {"name": "hello", "count": "not-a-number"}
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        codes = {e.code for e in result.errors}
        assert "INVALID_TYPE" in codes


# ---------------------------------------------------------------------------
# 9. Multiple errors returned for multiple violations
# ---------------------------------------------------------------------------


class TestMultipleErrors:
    """Field-level errors for each violation."""

    def test_multiple_violations_produce_multiple_errors(self):
        config = {"count": "bad", "extra": "nope"}  # missing name, wrong type, unknown field
        result = validate_config_against_schema(config, _SCHEMA)
        assert result.valid is False
        assert len(result.errors) >= 3
        codes = {e.code for e in result.errors}
        assert "REQUIRED" in codes
        assert "INVALID_TYPE" in codes
        assert "UNKNOWN_FIELD" in codes


# ---------------------------------------------------------------------------
# 10. Empty config against schema with no required fields returns valid=True
# ---------------------------------------------------------------------------


class TestEmptyConfigNoRequired:
    """Empty config valid when no required fields."""

    def test_empty_config_valid_when_no_required(self):
        schema = {
            "type": "object",
            "properties": {
                "optional_field": {"type": "string"},
            },
        }
        result = validate_config_against_schema({}, schema)
        assert result.valid is True
        assert result.errors == []
