"""Field type registry and per-type constraint validation.

Supports: string, number, boolean, date, datetime, enum, array, object,
reference, timecode, timerange, boundingBox, geoPoint. Validates field name
regex (camelCase), required displayName, 200-field cap, object depth, and
type-specific constraints (OTIO timecode/timerange, boundingBox bounds,
geoPoint lat/lon bounds).

"""

from __future__ import annotations

import math
import re
from enum import StrEnum

from domain.errors import (
    FieldNameCollisionError,
    InvalidTemporalSpatialConfigError,
    MaxFieldsExceededError,
    ObjectDepthExceededError,
    SchemaValidationError,
    SystemDefinedImmutableError,
)

__all__ = [
    "ALLOWED_FIELD_TYPES",
    "FIELD_NAME_PATTERN",
    "FieldUnit",
    "GEO_FIELD_TYPES",
    "MAX_FIELDS",
    "MAX_OBJECT_DEPTH",
    "SEGMENT_TIMERANGE_FIELD_NAME",
    "MAX_DISPLAY_NAME_LENGTH",
    "MAX_DISPLAY_NAME_LOCALES",
    "MAX_VALUE_NAMES",
    "assert_item_label",
    "assert_value_names",
    "UNIT_FIELD_TYPES",
    "assert_display_names",
    "assert_unit_fits_type",
    "inject_segment_timerange",
    "is_geo_field_type",
    "segment_timerange_descriptor",
    "validate_field_name",
    "validate_field",
    "validate_fields",
    "validate_object_depth",
    "validate_timecode_constraints",
    "validate_timerange_constraints",
    "validate_bounding_box_constraints",
    "validate_geo_point_constraints",
    "validate_reference_constraints",
    "validate_type_constraints",
    "derive_timecode_ms",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Every type an author may declare. Must equal the ``FieldType`` enum in
#: ``docs/api/schema.yaml`` (frozen) — a test asserts the two verbatim.
#:
#: ``text``, ``integer`` and ``openMap`` were added later. They were already
#: live on every other side of the contract and missing only here, which made this the
#: gate that refused them: ``validate_field`` rejects any type outside this set, so a
#: field the mapping generator can physically map could not be authored at all.
#:
#: * ``openMap`` is the extension-slot type. It is consumed by
#:   ``block_compiler``, ``capability``, ``path_resolver``, ``search_promotion``,
#:   ``display_tiers`` and ``mapping_generator`` (``→ flat_object``). Every one of
#:   those paths was unreachable while the type could not be declared.
#: * ``text`` versus ``string`` is the analyzed/keyword decision the generator makes
#:   (``text → text``, ``string → keyword``). Collapsing them here forced every
#:   human-prose field to be authored as an exact-match keyword.
#: * ``integer`` versus ``number`` is ``long`` versus ``double``.
#:
#: None of the three needs a constraint validator: ``validate_type_constraints`` passes
#: unregistered types through, which is the same treatment ``string`` and ``number``
#: already get.
ALLOWED_FIELD_TYPES = frozenset(
    {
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
)

#: The geo-classified field types — THE single source of truth for "is this field
#: geo?" inside the schema domain. The map-binding validator and the
#: wizard's location signal key on this classification.
#:
#: Consumers OUTSIDE the schema domain must key on the capabilities document's
#: ``keys.{field}.type`` VALUE, never on an import of this module — the entities
#: domain runs on a different Lambda layer and must not import the schema domain.
GEO_FIELD_TYPES: frozenset[str] = frozenset({"geoPoint"})


class FieldUnit(StrEnum):
    """What a number field measures. The closed set a screen formats a value by.

    ``px`` and ``plain`` format alike (digits as written) and differ in meaning. A field with
    no unit gets a grouped number. Documented as the API contract in ``docs/api/schema.yaml``.
    """

    BYTES = "bytes"
    BPS = "bps"
    KBPS = "kbps"
    HZ = "Hz"
    FPS = "fps"
    SECONDS = "seconds"
    MS = "ms"
    PX = "px"
    LUFS = "LUFS"
    PLAIN = "plain"


#: The only types that may hold a unit.
UNIT_FIELD_TYPES: frozenset[str] = frozenset({"number", "integer"})


def assert_unit_fits_type(field_type: str | None, unit: str | None, *, name: str = "") -> None:
    """A unit must be one of :class:`FieldUnit` and sit on a ``number`` or ``integer`` field.

    Raises ``FieldUnitInvalidError`` (``SCHEMA-084``). ``None`` is always fine: no unit.
    """
    from domain.errors import FieldUnitInvalidError  # noqa: PLC0415 — avoid import cycle

    if unit is None:
        return
    label = f"Field {name!r}" if name else "The field"
    if unit not in {u.value for u in FieldUnit}:
        raise FieldUnitInvalidError(
            f"{label} has unit {unit!r}, which is not one of "
            f"{', '.join(u.value for u in FieldUnit)}."
        )
    if field_type not in UNIT_FIELD_TYPES:
        raise FieldUnitInvalidError(
            f"{label} is a {field_type!r} field with unit {unit!r}; only "
            f"{' and '.join(sorted(UNIT_FIELD_TYPES))} fields hold a unit."
        )


#: Translated display names of a field: locale to text. Bounded so a field record and the version
#: snapshot that copies it stay small.
DISPLAY_NAME_LOCALE_PATTERN = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
MAX_DISPLAY_NAME_LOCALES = 8
MAX_DISPLAY_NAME_LENGTH = 200


def assert_display_names(
    display_names: object, *, name: str = "", where: str = "displayNames"
) -> None:
    """``displayNames`` is ``{locale: text}``: at most 8 locales, each ``xx`` or ``xx-XX``, each
    text 1 to 200 characters.

    Raises ``SchemaValidationError`` on ``displayNames`` (``where`` names the member in the
    message, so one rule serves the field's own name and the name of each enum value).
    """
    label = f"Field {name!r}" if name else "The field"
    member = where.split("[")[0]
    if not isinstance(display_names, dict):
        raise SchemaValidationError(
            f"{label} {where} must be an object of locale to text.", field=member
        )
    if len(display_names) > MAX_DISPLAY_NAME_LOCALES:
        raise SchemaValidationError(
            f"{label} has {len(display_names)} display name locales in {where}, more than the "
            f"{MAX_DISPLAY_NAME_LOCALES} allowed.",
            field=member,
        )
    for locale, text in display_names.items():
        if not isinstance(locale, str) or not DISPLAY_NAME_LOCALE_PATTERN.match(locale):
            raise SchemaValidationError(
                f"{label} {where} key {locale!r} is not a locale such as 'fr' or 'pt-BR'.",
                field=member,
            )
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_DISPLAY_NAME_LENGTH:
            raise SchemaValidationError(
                f"{label} {where}[{locale!r}] must be text of 1 to "
                f"{MAX_DISPLAY_NAME_LENGTH} characters.",
                field=member,
            )


#: The most enum values one field may name.
MAX_VALUE_NAMES = 256

#: An open enum's named value: what extractors and models store.
_ENUM_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+/ -]{0,127}$")

#: The most item keys an ``itemLabel`` may join.
MAX_ITEM_LABEL_KEYS = 4

_ITEM_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def assert_item_label(
    item_label: object,
    field_type: str | None,
    item_type: object,
    *,
    name: str = "",
) -> None:
    """``itemLabel`` names the keys of an object item a screen draws, in order.

    Only an ``array`` field whose items are ``object`` holds one: a list of people is drawn
    ``Anna Wong · Chief U.S. Economist`` from ``["name", "role"]``, and the keys live in the
    catalog, not in display code. At most :data:`MAX_ITEM_LABEL_KEYS` keys, each a plain
    identifier, no repeats. Raises ``SchemaValidationError`` on ``itemLabel``.
    """
    label = f"Field {name!r}" if name else "The field"
    if not isinstance(item_label, (list, tuple)):
        raise SchemaValidationError(
            f"{label} itemLabel must be a list of item keys.", field="itemLabel"
        )
    if not item_label:
        return
    if field_type != "array" or item_type != "object":
        raise SchemaValidationError(
            f"{label} is not a list of objects; only such a field has an itemLabel.",
            field="itemLabel",
        )
    if len(item_label) > MAX_ITEM_LABEL_KEYS:
        raise SchemaValidationError(
            f"{label} itemLabel names {len(item_label)} keys, more than the "
            f"{MAX_ITEM_LABEL_KEYS} allowed.",
            field="itemLabel",
        )
    if len(set(item_label)) != len(item_label):
        raise SchemaValidationError(f"{label} itemLabel repeats a key.", field="itemLabel")
    for key in item_label:
        if not isinstance(key, str) or not _ITEM_KEY.match(key):
            raise SchemaValidationError(
                f"{label} itemLabel key {key!r} is not a plain item key.", field="itemLabel"
            )


def assert_value_names(
    value_names: object,
    field_type: str | None,
    enum_values: object,
    *,
    name: str = "",
) -> None:
    """``valueNames`` is ``{value: {locale: text}}`` and only an ``enum`` field holds one.

    On a closed enum each key must be a value the enum has. On an open enum (no value list)
    each key is a known value, 1 to 128 characters of letters, digits, ``_``, ``-``, ``.``,
    ``+``, ``/`` or space; each ``{locale: text}`` follows the rule of
    :func:`assert_display_names` (at most 8 locales, locale ``xx`` or ``xx-XX``, text 1 to 200
    characters). Raises ``SchemaValidationError`` on ``valueNames``.
    """
    label = f"Field {name!r}" if name else "The field"
    if not isinstance(value_names, dict):
        raise SchemaValidationError(
            f"{label} valueNames must be an object of enum value to display names.",
            field="valueNames",
        )
    if not value_names:
        return
    if field_type != "enum":
        raise SchemaValidationError(
            f"{label} is a {field_type!r} field; only an enum field has valueNames.",
            field="valueNames",
        )
    # A closed enum names only its own values. An open enum (no value list) names the values
    # it is known to hold; a value it has no name for is shown as stored.
    values = (
        [v for v in enum_values if isinstance(v, str)]
        if isinstance(enum_values, (list, tuple))
        else []
    )
    if len(value_names) > MAX_VALUE_NAMES:
        raise SchemaValidationError(
            f"{label} names {len(value_names)} values, more than the {MAX_VALUE_NAMES} allowed.",
            field="valueNames",
        )
    for value, names in value_names.items():
        if values and value not in values:
            raise SchemaValidationError(
                f"{label} valueNames names {value!r}, which is not a value of the enum "
                f"({', '.join(values)}).",
                field="valueNames",
            )
        if not values and not (isinstance(value, str) and _ENUM_VALUE.match(value)):
            raise SchemaValidationError(
                f"{label} valueNames key {value!r} is not a plain enum value.",
                field="valueNames",
            )
        assert_display_names(names, name=name, where=f"valueNames[{value!r}]")


FIELD_NAME_PATTERN = re.compile(r"^[a-z][a-zA-Z0-9]*$")

MAX_FIELDS = 200
MAX_OBJECT_DEPTH = 5


def is_geo_field_type(field_type: str | None) -> bool:
    """Whether *field_type* is geo-classified (see :data:`GEO_FIELD_TYPES`).

    The one predicate the schema domain exposes for the question "may a map
    binding point at this field?". Callers inside the domain use this; callers
    outside read ``keys.{field}.type`` off the capabilities document.
    """
    return field_type in GEO_FIELD_TYPES


# ---------------------------------------------------------------------------
# Field name validation
# ---------------------------------------------------------------------------


def validate_field_name(name: str) -> None:
    """Validate camelCase field name.

    Must match ^[a-z][a-zA-Z0-9]*$ (no underscores, no leading uppercase).
    Raises SchemaValidationError if invalid.
    """
    if not name or not FIELD_NAME_PATTERN.match(name):
        raise SchemaValidationError(
            f"Invalid field name: {name!r}. Must be camelCase (^[a-z][a-zA-Z0-9]*$).",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="name",
        )


# ---------------------------------------------------------------------------
# OTIO time/spatial type validation
# ---------------------------------------------------------------------------


def derive_timecode_ms(value: int, rate: float) -> float:
    """Derive milliseconds from value and rate: ms = (value / rate) * 1000."""
    return (value / rate) * 1000.0


def validate_timecode_constraints(constraints: dict) -> None:
    """Validate timecode constraints (OTIO RationalTime).

    **This validates a DECLARATION, not an instance.** The only caller is
    :func:`validate_field`, which is handed a field *definition* — "this block has a
    field named ``startTimecode`` that holds a timecode" — never an actual timecode
    someone wrote. So nothing here may be required unless a declaration can state it.

    ``value`` is a specific frame index: it is **instance data**, and a declaration has
    no frame to name. It was required, which made ``timecode`` unsatisfiable by any
    declaration at all — the platform's own ``timecodeStart`` could not pass its own
    gate, and the retired seeder shipped it by routing around the validator entirely. The
    same trap was already found and fixed one type over: see the note on
    :func:`_validate_rational_time`, where requiring an integer "made the ``timerange``
    type unsatisfiable by the ranges the platform stores."

    All members are therefore optional, and every one that IS declared is still checked:
    value (number), rate (number > 0), rateNum (int > 0), rateDen (int > 0),
    dropFrame (bool), anchor (string).
    Derives (non-authoritative): seconds = value / rate, ms = seconds * 1000.
    Invalid config raises InvalidTemporalSpatialConfigError (SCHEMA-027).
    """
    if not isinstance(constraints, dict):
        raise InvalidTemporalSpatialConfigError("timecode constraints must be a dict")

    # Optional: value (number). Checked when declared, never demanded — see the docstring.
    value = constraints.get("value")
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise InvalidTemporalSpatialConfigError("timecode 'value' must be a number")

    # Optional: rate (number > 0). Declarable ("this field is expressed at 25 fps") but not
    # mandatory: the rate of a timecode is a property of the media, not of the field.
    rate = constraints.get("rate")
    if rate is not None and (
        isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0
    ):
        raise InvalidTemporalSpatialConfigError("timecode 'rate' must be a positive number")

    # Optional: rateNum (int > 0)
    rate_num = constraints.get("rateNum")
    if rate_num is not None and (not isinstance(rate_num, int) or rate_num <= 0):
        raise InvalidTemporalSpatialConfigError("timecode 'rateNum' must be a positive integer")

    # Optional: rateDen (int > 0)
    rate_den = constraints.get("rateDen")
    if rate_den is not None and (not isinstance(rate_den, int) or rate_den <= 0):
        raise InvalidTemporalSpatialConfigError("timecode 'rateDen' must be a positive integer")

    # Optional: dropFrame (bool)
    drop_frame = constraints.get("dropFrame")
    if drop_frame is not None and not isinstance(drop_frame, bool):
        raise InvalidTemporalSpatialConfigError("timecode 'dropFrame' must be a boolean")

    # Optional: anchor (string)
    anchor = constraints.get("anchor")
    if anchor is not None and not isinstance(anchor, str):
        raise InvalidTemporalSpatialConfigError("timecode 'anchor' must be a string")


def _validate_rational_time(member: dict, member_name: str) -> None:
    """Validate one OTIO RationalTime member of a timerange.

    Deliberately NOT ``validate_timecode_constraints``: a SMPTE timecode's value
    is an integer frame index, but ``RationalTime.value`` is a double. A cue at
    0.7s on a rate-1 timebase is ordinary, and requiring an integer here made
    the ``timerange`` type unsatisfiable by the ranges the platform stores.
    """
    value = member.get("value")
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidTemporalSpatialConfigError(
            f"timerange '{member_name}' requires 'value' as a number"
        )

    rate = member.get("rate")
    if rate is None or isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
        raise InvalidTemporalSpatialConfigError(
            f"timerange '{member_name}' requires 'rate' as a positive number"
        )


def validate_timerange_constraints(constraints: dict) -> None:
    """Validate timerange constraints (OTIO TimeRange).

    Required: start_time and duration, each a RationalTime dict
    (``value`` number, ``rate`` positive number).
    Derives (non-authoritative): startMs, endMs.
    Invalid config raises InvalidTemporalSpatialConfigError (SCHEMA-027).
    """
    if not isinstance(constraints, dict):
        raise InvalidTemporalSpatialConfigError("timerange constraints must be a dict")

    start_time = constraints.get("start_time")
    if start_time is None or not isinstance(start_time, dict):
        raise InvalidTemporalSpatialConfigError(
            "timerange constraints require 'start_time' as a dict"
        )
    _validate_rational_time(start_time, "start_time")

    duration = constraints.get("duration")
    if duration is None or not isinstance(duration, dict):
        raise InvalidTemporalSpatialConfigError(
            "timerange constraints require 'duration' as a dict"
        )
    _validate_rational_time(duration, "duration")


def validate_bounding_box_constraints(constraints: dict) -> None:
    """Validate boundingBox constraints.

    All of x, y, w, h must be present and in [0, 1].
    Invalid config raises InvalidTemporalSpatialConfigError (SCHEMA-027).
    """
    if not isinstance(constraints, dict):
        raise InvalidTemporalSpatialConfigError("boundingBox constraints must be a dict")

    for key in ("x", "y", "w", "h"):
        val = constraints.get(key)
        if val is None:
            raise InvalidTemporalSpatialConfigError(f"boundingBox constraints require '{key}'")
        if not isinstance(val, (int, float)):
            raise InvalidTemporalSpatialConfigError(f"boundingBox '{key}' must be a number")
        if val < 0 or val > 1:
            raise InvalidTemporalSpatialConfigError(
                f"boundingBox '{key}' must be in [0, 1], got {val}"
            )


#: Per-member bounds for a WGS 84 coordinate, in declaration order.
_GEO_POINT_BOUNDS: tuple[tuple[str, float, float], ...] = (
    ("lat", -90.0, 90.0),
    ("lon", -180.0, 180.0),
)


def validate_geo_point_constraints(constraints: dict) -> None:
    """Validate geoPoint constraints — a WGS 84 lat/lon coordinate carrier.

    Both members are OPTIONAL: the *type* is the classification (geo consumers
    read the type, not the constraints), so a declared anchor coordinate is a
    convenience, not a requirement. When supplied, ``lat`` must be a finite
    number in [-90, 90] and ``lon`` a finite number in [-180, 180]. Bools are
    rejected explicitly (``isinstance(True, int)`` is True — same guard as
    :func:`_validate_rational_time`). Unknown keys are ignored, matching
    :func:`validate_bounding_box_constraints`, which reads only the keys it
    knows about.

    Invalid config raises InvalidTemporalSpatialConfigError (SCHEMA-027) — the
    existing "invalid temporal or *spatial* field configuration" code, reused
    rather than duplicated for geo.
    """
    if not isinstance(constraints, dict):
        raise InvalidTemporalSpatialConfigError("geoPoint constraints must be a dict")

    for key, low, high in _GEO_POINT_BOUNDS:
        val = constraints.get(key)
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise InvalidTemporalSpatialConfigError(f"geoPoint '{key}' must be a number")
        if not math.isfinite(val):
            raise InvalidTemporalSpatialConfigError(f"geoPoint '{key}' must be a finite number")
        if val < low or val > high:
            raise InvalidTemporalSpatialConfigError(
                f"geoPoint '{key}' must be in [{low:g}, {high:g}], got {val}"
            )


# ---------------------------------------------------------------------------
# Reference validation
# ---------------------------------------------------------------------------


def validate_reference_constraints(constraints: dict) -> None:
    """Validate reference field constraints.

    Must have targetSchema (str) and targetField (str).
    Invalid config raises SchemaValidationError.
    """
    if not isinstance(constraints, dict):
        raise SchemaValidationError(
            "reference constraints must be a dict",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="constraints",
        )

    target_schema = constraints.get("targetSchema")
    if not target_schema or not isinstance(target_schema, str):
        raise SchemaValidationError(
            "reference constraints require 'targetSchema' as a non-empty string",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="constraints.targetSchema",
        )

    target_field = constraints.get("targetField")
    if not target_field or not isinstance(target_field, str):
        raise SchemaValidationError(
            "reference constraints require 'targetField' as a non-empty string",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="constraints.targetField",
        )


# ---------------------------------------------------------------------------
# Type-specific constraint router
# ---------------------------------------------------------------------------

_TYPE_VALIDATORS: dict[str, object] = {
    "timecode": validate_timecode_constraints,
    "timerange": validate_timerange_constraints,
    "boundingBox": validate_bounding_box_constraints,
    # geoPoint is dispatched here beside its spatial sibling, but is deliberately
    # ABSENT from the "requires constraints" set below: the type alone carries
    # the geo classification, so a bare ``geoPoint`` field is valid.
    "geoPoint": validate_geo_point_constraints,
    "reference": validate_reference_constraints,
}

#: Registered types whose constraints are MANDATORY, split by the error each one
#: answers with. Listed explicitly rather than derived from ``_TYPE_VALIDATORS``:
#: a future validator whose constraints are genuinely optional must be able to
#: pass through here, which deriving the set would silently prevent.
#:
#: ``timecode`` and ``timerange`` are deliberately ABSENT. Constraints are only
#: demandable when a *declaration* can supply them, and theirs cannot: a timecode's
#: ``value`` is a frame index and a timerange's ``start_time``/``duration`` are an
#: actual span — instance data, which a field definition does not have. Requiring them
#: made both types unsatisfiable by any declaration, so the platform catalog shipped
#: ``timecodeStart`` without constraints and did not route itself through this gate at
#: all. They keep their validators: anything a declaration DOES state (a rate, a
#: dropFrame flag) is still checked.
_TEMPORAL_SPATIAL_TYPES = ("timecode", "timerange", "boundingBox")
_CONSTRAINTS_REQUIRED = ("boundingBox", "reference")


def validate_type_constraints(field_type: str, constraints: dict | None) -> None:
    """Route to the appropriate type-specific validator.

    Only types with registered validators are checked. Types without a
    registered validator (string, number, boolean, etc.) pass through — their
    constraints are accepted without type-specific validation.
    """
    validator = _TYPE_VALIDATORS.get(field_type)
    if validator is None:
        return

    if constraints is not None:
        validator(constraints)  # type: ignore[operator]
        return

    # A registered type arrived with no constraints at all.
    if field_type not in _CONSTRAINTS_REQUIRED:
        return
    if field_type in _TEMPORAL_SPATIAL_TYPES:
        raise InvalidTemporalSpatialConfigError(f"'{field_type}' field requires constraints")
    raise SchemaValidationError(
        f"'{field_type}' field requires constraints",
        error_code="SCHEMA_VALIDATION_ERROR",
        field="constraints",
    )


# ---------------------------------------------------------------------------
# Single field validation
# ---------------------------------------------------------------------------


def validate_field(field: dict) -> None:
    """Validate a single field definition.

    Checks: name (camelCase regex), displayName (required), type (allowed set),
    and type-specific constraints. The 'access' attribute is accepted without
    enforcement (reserved for future use).
    """
    if not isinstance(field, dict):
        raise SchemaValidationError(
            "Field must be a dict",
            error_code="SCHEMA_VALIDATION_ERROR",
        )

    # Name validation
    name = field.get("name")
    if not name or not isinstance(name, str):
        raise SchemaValidationError(
            "Field must have a 'name' (string)",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="name",
        )
    validate_field_name(name)

    # displayName required
    display_name = field.get("displayName")
    if not display_name or not isinstance(display_name, str):
        raise SchemaValidationError(
            f"Field '{name}' must have a 'displayName' (non-empty string)",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="displayName",
        )

    # Type validation
    field_type = field.get("type")
    if not field_type or field_type not in ALLOWED_FIELD_TYPES:
        raise SchemaValidationError(
            f"Field '{name}' has invalid type: {field_type!r}. "
            f"Allowed: {sorted(ALLOWED_FIELD_TYPES)}",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="type",
        )

    # Type-specific constraint validation
    constraints = field.get("constraints")
    validate_type_constraints(field_type, constraints)

    # 'access' attribute is accepted (no enforcement — reserved)
    # No validation needed for access


# ---------------------------------------------------------------------------
# Multi-field validation
# ---------------------------------------------------------------------------


def validate_fields(fields: list[dict]) -> None:
    """Validate a list of fields.

    Checks:
    - 200-field cap (SCHEMA-011)
    - Field name collision (SCHEMA-005)
    - Individual field validation
    - Object depth (SCHEMA-012)
    """
    if not isinstance(fields, list):
        raise SchemaValidationError(
            "Fields must be a list",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="fields",
        )

    # 200-field cap
    if len(fields) > MAX_FIELDS:
        raise MaxFieldsExceededError(
            f"Resolved schema exceeds {MAX_FIELDS} fields (got {len(fields)})"
        )

    # Name collision detection
    seen_names: set[str] = set()
    for field in fields:
        # Validate each field individually first
        validate_field(field)

        name = field["name"]
        if name in seen_names:
            raise FieldNameCollisionError(f"Field name '{name}' appears more than once")
        seen_names.add(name)

    # Object depth validation
    validate_object_depth(fields)


def validate_object_depth(fields: list[dict], current_depth: int = 0) -> None:
    """Check nested object depth <= 5 (SCHEMA-012).

    Recursively validates nested object fields.
    """
    if current_depth > MAX_OBJECT_DEPTH:
        raise ObjectDepthExceededError(f"Object nesting exceeds depth {MAX_OBJECT_DEPTH}")

    for field in fields:
        if not isinstance(field, dict):
            continue
        if field.get("type") == "object":
            # Object fields may have nested fields in constraints or subFields
            sub_fields = None
            constraints = field.get("constraints")
            if isinstance(constraints, dict):
                sub_fields = constraints.get("fields") or constraints.get("properties")
            # Also check a top-level 'fields' / 'subFields' key
            if sub_fields is None:
                sub_fields = field.get("fields") or field.get("subFields")

            if isinstance(sub_fields, list) and sub_fields:
                validate_object_depth(sub_fields, current_depth + 1)


# ---------------------------------------------------------------------------
# OTIO timerange injection
# ---------------------------------------------------------------------------

#: The one platform-injected field on every segment-grain schema.
SEGMENT_TIMERANGE_FIELD_NAME = "timerange"


def segment_timerange_descriptor(schema_id: str | None = None) -> dict:
    """The canonical raw descriptor for the injected OTIO ``timerange`` field.

    ``system_defined`` (so the SCHEMA-007 floor forces ``editable=False``) and
    ``required``. When ``schema_id`` is given the field id is derived the same
    way the system-catalog seeder derives ids (``fld-{stem}-{name}``), so the
    injected field's id is stable across versions — otherwise breaking-change
    detection would see a remove+add on every new version.

    Only the genuinely-OTIO part is injected. ``label`` / ``confidence`` /
    ``notes`` are Media Lake conventions offered as a droppable default
    template, not injected.
    """
    descriptor: dict = {
        "name": SEGMENT_TIMERANGE_FIELD_NAME,
        "display_name": "Time Range",
        "type": "timerange",
        "system_defined": True,
        "required": True,
        "description": (
            "OTIO TimeRange — {start_time, duration}, each a RationalTime "
            "{value, rate}. Platform-injected on every segment-grain schema; "
            "boundaries change only by publishing a new version of the "
            "namespace, never through a metadata edit."
        ),
    }
    if schema_id:
        stem = schema_id.removeprefix("sch-")
        descriptor["field_id"] = f"fld-{stem}-{SEGMENT_TIMERANGE_FIELD_NAME}"
    return descriptor


def inject_segment_timerange(
    fields: list[dict] | None,
    *,
    grain: str,
    schema_id: str | None = None,
) -> list[dict]:
    """Inject the OTIO ``timerange`` field into a segment-grain field set.

     The invariant that replaces the seeder's ``_SEGMENT_CORE`` convention
    : every ``grain == "segment"`` schema carries the platform-owned
     ``timerange``, whether authored by a tenant or seeded by the platform. The
     author cannot omit it (it is injected), redefine it, or mark it editable
     (any author-supplied field named ``timerange`` is rejected outright —
     matching the platform rule that system-defined fields are never client-
     writable).

     Args:
         fields: Raw field descriptors as supplied (camelCase or snake_case).
         grain: The schema grain; non-segment grains pass through unchanged.
         schema_id: When known, pins the injected field id (stable across
             versions so breaking-change detection never sees a remove+add).

     Returns:
         A new list with the canonical descriptor first.

     Raises:
         SystemDefinedImmutableError: When the author supplies a ``timerange``
             field of their own (SCHEMA-007 — 403, nothing persisted).
    """
    supplied = list(fields or [])
    if grain != "segment":
        return supplied
    for f in supplied:
        name = str(f.get("name") or "").strip()
        if name.lower() == SEGMENT_TIMERANGE_FIELD_NAME:
            raise SystemDefinedImmutableError(
                "Field 'timerange' is platform-injected on segment-grain schemas "
                "(OTIO TimeRange) and cannot be declared, redefined, or marked "
                "editable"
            )
    return [segment_timerange_descriptor(schema_id), *supplied]
