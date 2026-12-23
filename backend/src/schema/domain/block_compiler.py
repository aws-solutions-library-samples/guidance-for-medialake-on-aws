"""Compile one block version to a standalone Draft 2020-12 artifact.

A block compiles to one object schema whose properties are the block's own named fields plus
the ``_block`` stamp. There is no ``$ref`` into another block and no placement: every block is
the value of its own namespace, so the artifact validates exactly that value.

Mechanics settled **against the validator the consumer side actually runs** rather than
against the specification:

* **A closed block uses ``unevaluatedProperties: false``** on the object, so a key the block
  does not name is a validation error. ``additionalProperties: false`` is never emitted as a
  closure: the closure is ``unevaluatedProperties``, which every consumer validator honours.
* **An open block accepts loose keys** beside the named ones, bounded by
  :data:`LOOSE_KEY_PATTERN`, :data:`LOOSE_MAX_KEYS` and :data:`LOOSE_MAX_DEPTH`. The limits are
  expressed in the schema itself, so every validator enforces them the same way.
* **``"_block": {"const": "{namespace}@{major}"}``** is declared in the properties, so a
  stamped value is never a loose key. The ``const`` makes a *wrong* stamp a validation failure
  rather than a convention violation, which is what lets the stamp be trusted for capability
  joins and error grouping.

This compiler never emits ``$dynamicRef``: the indirection buys nothing here and no two
validators agree on its annotation behaviour.

``x-medialake-capabilities`` is keyed ``(blockId, fieldId)``.

"""

from __future__ import annotations

from typing import Any

from domain.errors import ZeroResolvedFieldsError
from domain.hashing import canonical_hash
from domain.path_resolver import ResolvedBlockField, resolve_fields
from domain.records import Block, BlockVersion, block_major_token
from domain.vocabulary import Rung

__all__ = [
    "COMPILED_SCHEMA_DIALECT",
    "compile_block_major",
    "compute_artifact_hash",
    "field_to_json_schema",
]

COMPILED_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

#: The artifact's own format. Bumped when the shape of a compiled artifact changes.
COMPILER_FORMAT_VERSION = 2

#: What a loose key (one an open block does not name) may be called.
LOOSE_KEY_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$"
#: The most keys one value of an open block may carry, named and loose together. JSON Schema
#: cannot count only the keys a block does not name, so the bound is on the whole object.
LOOSE_MAX_KEYS = 200
#: The deepest a loose key may sit: a top-level loose key is depth 1; a key inside its object
#: value is depth 2. A key at the deepest level holds a scalar or an array of scalars only.
LOOSE_MAX_DEPTH = 6

#: The stamp property. Underscore-prefixed so it cannot collide with a field wire
#: name, which the field-name pattern forbids from starting with one.
BLOCK_STAMP = "_block"


def field_to_json_schema(field: ResolvedBlockField) -> dict[str, Any]:
    """Map one resolved field to its JSON Schema fragment.

    The temporal and spatial types are **structural and not interchangeable with
    the obvious guesses** — a ``timerange`` is ``startTime`` + ``duration``, never
    start + end, because a start/end pair cannot express an open-ended range and
    forces duration to be re-derived on every operation. Their shapes are pinned
    in the frozen contract (``RationalTime``, ``TimeRange``, ``BoundingBox``) and
    reproduced here rather than referenced, because a compiled artifact has to
    stand alone at a consumer that never reads the OpenAPI document.
    """
    return _schema_for_type(field.field_type, field.constraints or {})


def _schema_for_type(field_type: str, constraints: dict[str, Any]) -> dict[str, Any]:
    """One field type plus its constraints as a JSON Schema fragment.

    Split out of :func:`field_to_json_schema` so an array's ``items`` can be built by
    the **same** code that builds a top-level field. ``_subtype_schema`` used to carry
    its own scalar-only map, which meant an array of any structural type — a relationship
    that occurs at several timecodes being the case that matters — compiled to
    ``items: {type: "string"}``. That validates, publishes, and rejects every real
    payload at write time, which is the worst available failure mode: the artifact looks
    authored and is wrong.
    """
    constraints = constraints or {}

    def _with_bounds(schema: dict[str, Any], *keys: str) -> dict[str, Any]:
        for key in keys:
            if constraints.get(key) is not None:
                schema[key] = constraints[key]
        return schema

    if field_type in ("string", "text"):
        return _with_bounds({"type": "string"}, "minLength", "maxLength", "pattern")
    if field_type == "number":
        return _with_bounds({"type": "number"}, "minimum", "maximum")
    if field_type == "integer":
        return _with_bounds({"type": "integer"}, "minimum", "maximum")
    if field_type == "boolean":
        return {"type": "boolean"}
    if field_type == "date":
        return {"type": "string", "format": "date"}
    if field_type == "dateTime":
        return {"type": "string", "format": "date-time"}
    if field_type == "enum":
        values = constraints.get("enum")
        if values is None:
            # An OPEN enum: no closed set declared (codec, container, colorSpace…). It
            # compiled to ``enum: []``, which matches nothing, so every open enum in the
            # catalog was unwritable the moment compiled validation ran. An explicit empty
            # list is different and kept: it is a tightening meet with no survivors, which
            # conflict detection reports.
            return {"type": "string"}
        # Sorted so the artifact is byte-stable: the declared order of an enum is
        # not part of its meaning, but it would be part of the hash.
        return {"type": "string", "enum": sorted(values)}
    if field_type == "array":
        return _with_bounds(
            {"type": "array", "items": _subtype_schema(constraints.get("items"))},
            "minItems",
            "maxItems",
        )
    if field_type == "object":
        # Open internally, like a block: a nested object's declared properties are
        # a floor, and closing it here would reject an extension slot's contents.
        return {"type": "object"}
    if field_type == "openMap":
        # The middle rung. One mapping entry however many keys it holds, so the
        # values are unconstrained by design — constraining them would imply a
        # per-key mapping, which is the thing openMap exists to avoid.
        return {"type": "object"}
    if field_type == "reference":
        return {
            "type": "object",
            "properties": {
                "targetBlockId": {"type": "string"},
                "targetFieldId": {"type": "string"},
            },
            "required": ["targetBlockId"],
        }
    if field_type == "timecode":
        return _rational_time_schema()
    if field_type == "timerange":
        return {
            "type": "object",
            "properties": {
                "startTime": _rational_time_schema(),
                "duration": _rational_time_schema(),
            },
            "required": ["startTime", "duration"],
        }
    if field_type == "boundingBox":
        return {
            "type": "object",
            "properties": {
                "x": {"type": "number", "minimum": 0, "maximum": 1},
                "y": {"type": "number", "minimum": 0, "maximum": 1},
                "w": {"type": "number", "minimum": 0, "maximum": 1},
                "h": {"type": "number", "minimum": 0, "maximum": 1},
            },
            "required": ["x", "y", "w", "h"],
        }
    # An unknown type compiles to an unconstrained schema rather than raising:
    # the field type vocabulary is validated at authoring time, and failing
    # compilation here would take a whole block down over one
    # field.
    return {}


def _rational_time_schema() -> dict[str, Any]:
    """``RationalTime``: a value and a rate, with the exact rational available.

    ``rateNum``/``rateDen`` exist because NTSC rates are not representable as
    floats — 24000/1001 is the canonical case — and rounding a rate silently
    shifts every timecode derived from it. ``dropFrame`` is display-only.
    """
    return {
        "type": "object",
        "properties": {
            "value": {"type": "number"},
            "rate": {"type": "number"},
            "rateNum": {"type": "integer"},
            "rateDen": {"type": "integer"},
            "dropFrame": {"type": "boolean"},
            "anchor": {"type": "string"},
        },
        "required": ["value", "rate"],
    }


def _subtype_schema(subtype: Any) -> dict[str, Any]:
    """The ``items`` schema for an array field.

    A declared dict is taken verbatim (an author may write the item schema out). A type
    NAME is routed through :func:`_schema_for_type`, so ``timecode`` yields a RationalTime
    object and ``timerange`` a TimeRange — not the ``{"type": "string"}`` this returned for
    every non-scalar before. The scalar fast path is kept because it also fixes the
    ``dateTime`` spelling, which differs from the field-type vocabulary's ``datetime``.

    The string fallback survives only for a genuinely unrecognised name: changing it to an
    unconstrained schema would quietly widen arrays that rely on it today.
    """
    if isinstance(subtype, dict):
        return subtype
    scalars = {
        "string": {"type": "string"},
        "number": {"type": "number"},
        "integer": {"type": "integer"},
        "boolean": {"type": "boolean"},
        "date": {"type": "string", "format": "date"},
        "dateTime": {"type": "string", "format": "date-time"},
    }
    name = str(subtype)
    if name in scalars:
        return scalars[name]
    structural = _schema_for_type(name, {})
    return structural or {"type": "string"}


def _loose_value_schema(depth: int) -> dict[str, Any]:
    """The schema for the value of a loose key at ``depth`` (1 for a top-level loose key).

    Unrolled rather than recursive: ``$ref`` recursion would need ``$defs`` and a validator
    that resolves it, and the artifact must stay self-contained. At :data:`LOOSE_MAX_DEPTH`
    only scalars and arrays of scalars are allowed, so nothing nests deeper.
    """
    scalar = {"type": ["string", "number", "boolean", "null"]}
    if depth >= LOOSE_MAX_DEPTH:
        return {"anyOf": [scalar, {"type": "array", "items": scalar}]}
    inner = _loose_value_schema(depth + 1)
    return {
        "anyOf": [
            scalar,
            {"type": "array", "items": inner},
            {
                "type": "object",
                "maxProperties": LOOSE_MAX_KEYS,
                "propertyNames": {"pattern": LOOSE_KEY_PATTERN},
                "additionalProperties": inner,
            },
        ]
    }


def _block_object(
    block: Block, version: BlockVersion, fields: list[ResolvedBlockField]
) -> dict[str, Any]:
    """The block's object: the stamp, the named properties, and the closure rule.

    A closed block (``version.open`` false) refuses every key it does not name. An open block
    accepts loose keys: ``additionalProperties`` carries the value limits, ``propertyNames``
    the key rule (a named key or a loose-pattern key) and ``maxProperties`` the key count
    (named and loose together).
    """
    properties: dict[str, Any] = {
        BLOCK_STAMP: {"const": block_major_token(block.namespace, version.major)}
    }
    required: list[str] = []
    for field in fields:
        properties[field.name] = field_to_json_schema(field)
        if field.required:
            required.append(field.name)

    entry: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        entry["required"] = sorted(required)
    if version.open:
        entry["propertyNames"] = {
            "anyOf": [{"enum": sorted(properties)}, {"pattern": LOOSE_KEY_PATTERN}]
        }
        entry["maxProperties"] = LOOSE_MAX_KEYS
        entry["additionalProperties"] = _loose_value_schema(1)
    else:
        entry["unevaluatedProperties"] = False
    return entry


def _capability_entries(resolved: list[ResolvedBlockField]) -> dict[str, Any]:
    """``x-medialake-capabilities``, keyed ``blockId:fieldId``.

    Shared by both compilers rather than written twice: a consumer joins on this key, so two
    derivations of it are two chances for the join to break.
    """
    capabilities: dict[str, Any] = {}
    for field in resolved:
        block_id, field_id = field.capability_key
        capabilities[f"{block_id}:{field_id}"] = {
            "blockId": block_id,
            "fieldId": field_id,
            "name": field.name,
            "fieldType": field.field_type,
            "rung": str(field.rung),
            "editable": field.capability.editable,
            "searchable": field.capability.searchable,
            "filterable": field.capability.filterable,
            "sortable": field.capability.sortable,
            "matchStrategies": sorted(field.capability.match_strategies),
        }
        if field.source_tag is not None:
            capabilities[f"{block_id}:{field_id}"]["sourceTag"] = field.source_tag
    return capabilities


def resolve_block_major(
    block: Block, version: BlockVersion, *, member_order: bool = True
) -> list[ResolvedBlockField]:
    """The resolved fields of ONE block major, in member order by default.

    ``member_order=False`` keeps the resolver's own order (sorted by name), which is what the
    compiled artifact is built from, so its bytes are stable.

    Split out of :func:`compile_block_major` so the artifact route can describe the same
    fields the artifact was compiled from, instead of re-resolving them another way.

    Raises:
        ZeroResolvedFieldsError: the major resolves to no fields (``SCHEMA-015``).
    """
    resolved = resolve_fields(block, version)
    if not resolved:
        raise ZeroResolvedFieldsError(
            f"Block major {block.namespace}@{version.major} resolves to zero fields. An "
            "empty artifact validates every document, so it would silently disable "
            "validation (SCHEMA-015)."
        )
    if not member_order:
        return list(resolved)
    order = {ref.name: index for index, ref in enumerate(version.fields)}
    return sorted(resolved, key=lambda field: order.get(field.name, len(order)))


def describe_block_fields(resolved: list[ResolvedBlockField]) -> list[dict[str, Any]]:
    """What each field of a block major MEANS, for a consumer that authors against it.

    The compiled artifact is a validator's view — types and closed vocabularies — and
    deliberately carries no prose. A consumer that has to ask a model or a person for the
    field (a Pegasus segment definition built from the lane it writes, a form) needs the
    catalog's display name and description as well, and the vocabulary in its DECLARED
    order rather than the artifact's sorted, hash-stable one.
    """
    described: list[dict[str, Any]] = []
    for field in resolved:
        constraints = dict(field.constraints or {})
        entry: dict[str, Any] = {
            "name": field.name,
            "fieldId": field.field_id,
            "type": field.field_type,
            "required": field.required,
            "displayName": field.display_name,
            "description": field.description,
            "unit": field.unit,
            "enum": list(constraints["enum"])
            if isinstance(constraints.get("enum"), list)
            else None,
            "itemType": constraints.get("items") if field.field_type == "array" else None,
            "constraints": constraints,
        }
        if field.source_tag is not None:
            entry["sourceTag"] = field.source_tag
        described.append(entry)
    return described


def compile_block_major(block: Block, version: BlockVersion) -> dict[str, Any]:
    """Compile ONE block major to a standalone artifact.

    The payload *is* the block's object, so its properties sit at the top level: consumers
    read ``compiled["properties"]`` directly (the entity field-set resolver returns
    "unresolvable" on an empty one). Whether the object is closed or open is the version's
    ``open`` switch.

    Raises:
        ZeroResolvedFieldsError: the major resolves to no fields (``SCHEMA-015``). A
            constraint-free document validates anything, so handing one back would silently
            disable validation for that namespace.
    """
    resolved = resolve_block_major(block, version, member_order=False)
    return {
        "$schema": COMPILED_SCHEMA_DIALECT,
        "$id": f"urn:medialake:block:{block.block_id}@{version.major}",
        **_block_object(block, version, resolved),
        "x-medialake-capabilities": _capability_entries(resolved),
        "x-medialake-compiler-format-version": COMPILER_FORMAT_VERSION,
    }


def compute_artifact_hash(artifact: dict[str, Any]) -> str:
    """A deterministic hash of a compiled artifact."""
    return canonical_hash(artifact)


def compiled_rungs(artifact: dict[str, Any]) -> dict[str, Rung]:
    """``{blockId:fieldId: rung}`` read off a compiled artifact.

    A convenience for the search plane, which needs the rung to decide whether a
    field can be bound at all — and reading it from the artifact rather than
    recomputing it means the two cannot disagree.
    """
    out: dict[str, Rung] = {}
    for key, entry in artifact.get("x-medialake-capabilities", {}).items():
        out[key] = Rung(entry.get("rung", str(Rung.BOUND)))
    return out
