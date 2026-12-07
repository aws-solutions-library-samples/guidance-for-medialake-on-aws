"""Node configuration validation — pure Python, no AWS imports.

Validates node configuration dicts against JSON Schema (draft-07)
using jsonschema.Draft7Validator. Returns structured ValidationResult
with field-level errors and machine-readable error codes.
"""

from __future__ import annotations

from typing import Any

import jsonschema

from domain.models import ValidationError, ValidationResult

# ---------------------------------------------------------------------------
# Error code classification
# ---------------------------------------------------------------------------

_ERROR_CODE_MAP: dict[str, str] = {
    "required": "REQUIRED",
    "minimum": "OUT_OF_RANGE",
    "maximum": "OUT_OF_RANGE",
    "exclusiveMinimum": "OUT_OF_RANGE",
    "exclusiveMaximum": "OUT_OF_RANGE",
    "minLength": "TOO_SHORT",
    "maxLength": "TOO_LONG",
    "pattern": "PATTERN_MISMATCH",
    "enum": "INVALID_OPTION",
    "type": "INVALID_TYPE",
    "additionalProperties": "UNKNOWN_FIELD",
    "maxItems": "TOO_MANY_SELECTIONS",
}


def _classify_error(error: jsonschema.ValidationError) -> str:
    """Map a jsonschema validation error to a machine-readable error code."""
    return _ERROR_CODE_MAP.get(error.validator, "INVALID_TYPE")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_config_against_schema(config: dict, schema: dict) -> ValidationResult:
    """Validate a node configuration dict against a JSON Schema (draft-07).

    Returns a ValidationResult with valid=True and empty errors if the config
    satisfies the schema, or valid=False with field-level errors otherwise.
    """
    validator = jsonschema.Draft7Validator(schema)
    errors: list[ValidationError] = []

    for error in sorted(validator.iter_errors(config), key=lambda e: list(e.path)):
        field = ".".join(str(p) for p in error.absolute_path) if error.absolute_path else "$"
        errors.append(
            ValidationError(
                field=field,
                message=error.message,
                code=_classify_error(error),
            )
        )

    return ValidationResult(valid=len(errors) == 0, errors=errors)


def _strip_required(schema: Any) -> Any:
    """Recursively remove ``required`` keywords from a JSON Schema copy.

    Used for partial-preset validation: provided
    properties still validate against their constraints, but
    required-field completeness is not enforced at any nesting depth.
    """
    if isinstance(schema, dict):
        return {k: _strip_required(v) for k, v in schema.items() if k != "required"}
    if isinstance(schema, list):
        return [_strip_required(v) for v in schema]
    return schema


def validate_config_partial(config: dict, schema: dict) -> ValidationResult:
    """Validate only the provided properties of a partial preset config.

    Property-by-property validation against the node version's
    ``configSchema`` with all ``required`` keywords stripped — a partial
    preset sets a subset of fields, so completeness is never enforced,
    while type/range/enum/pattern constraints still apply (partial
    presets).
    """
    return validate_config_against_schema(config, _strip_required(schema))
