"""One block compiles to one standalone artifact: type mapping, closed and open blocks.

A block is the value of its own namespace, so the artifact validates exactly that value. The
version's ``open`` switch decides whether a key the block does not name is refused (closed) or
accepted as a loose key within bounds (open).
"""

from __future__ import annotations

import pytest
from domain.block_compiler import (
    BLOCK_STAMP,
    COMPILED_SCHEMA_DIALECT,
    LOOSE_MAX_DEPTH,
    LOOSE_MAX_KEYS,
    compile_block_major,
    compute_artifact_hash,
    field_to_json_schema,
)
from domain.errors import ZeroResolvedFieldsError
from domain.path_resolver import ResolvedBlockField
from domain.records import Block, BlockFieldReference, BlockVersion, Capability, Field
from domain.vocabulary import Origin, Plane, Scope, VersionStatus
from jsonschema import Draft202012Validator

# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------


def _resolved(field_type: str, constraints: dict) -> ResolvedBlockField:
    """A ResolvedBlockField built directly.

    The other compiler tests here go through ``resolve_paths`` because they are asserting
    something about resolution. These are asserting one type mapping, so the field is built
    directly rather than staging a block, a version and a mount to reach it.
    """
    return ResolvedBlockField(
        path="occursAt",
        name="occursAt",
        field_id="fld-occurs",
        block_id="blk-mentions",
        namespace="acme.mentions",
        major=1,
        field_type=field_type,
        required=False,
        constraints=constraints,
        capability=Capability(),
    )


def test_an_array_of_timecodes_compiles_to_rational_times() -> None:
    """A relationship observed at several points in time — the case that found this.

    ``_subtype_schema`` carried its own scalar-only map (string/number/integer/boolean/
    date/dateTime) and fell through to ``{"type": "string"}`` for everything else. So an
    array of timecodes compiled to an array of STRINGS: the block published, the artifact
    looked authored, and every real payload was rejected at write time against a shape
    nobody chose. Both paths now build items with the same code that builds a top-level
    field.
    """
    schema = field_to_json_schema(_resolved("array", {"items": "timecode"}))
    assert schema["type"] == "array"
    items = schema["items"]
    assert items["type"] == "object", (
        f"an array of timecodes compiled to {items!r} — a RationalTime is an object, and a "
        "string here validates at publish and refuses every payload at write."
    )
    assert set(items["required"]) == {"value", "rate"}
    # The exact rational travels per item: 24000/1001 is not representable as a float, and
    # rounding a rate shifts every timecode derived from it.
    assert {"rateNum", "rateDen"} <= set(items["properties"])


@pytest.mark.parametrize(
    ("item_type", "expected_keys"),
    [
        ("timerange", {"startTime", "duration"}),
        ("boundingBox", {"x", "y", "w", "h"}),
        ("reference", {"targetBlockId", "targetFieldId"}),
    ],
)
def test_arrays_of_the_other_structural_types_keep_their_shape(item_type, expected_keys) -> None:
    """Timecode is the one the requirement named; it was never the only one affected."""
    items = field_to_json_schema(_resolved("array", {"items": item_type}))["items"]
    assert items["type"] == "object"
    assert expected_keys <= set(items["properties"])


def test_scalar_item_types_are_unchanged() -> None:
    """The regression check on the fix. ``dateTime`` in particular is spelled differently
    here than in the field-type vocabulary (``datetime``), so the scalar fast path is kept
    rather than folded into the general one."""
    assert field_to_json_schema(_resolved("array", {"items": "string"}))["items"] == {
        "type": "string"
    }
    assert field_to_json_schema(_resolved("array", {"items": "dateTime"}))["items"] == {
        "type": "string",
        "format": "date-time",
    }


def test_an_unrecognised_item_type_still_falls_back_to_string() -> None:
    """Deliberately preserved. Widening this to an unconstrained schema would quietly
    loosen every array that relies on the fallback today, which is a different change from
    the one being made."""
    assert field_to_json_schema(_resolved("array", {"items": "sideways"}))["items"] == {
        "type": "string"
    }


def test_an_enum_with_no_vocabulary_compiles_open_not_to_an_empty_enum() -> None:
    """An enum field that declares no values is OPEN (the catalog's ``allowed_values=None``).

    Compiling it to ``enum: []`` matched nothing, so ``storyType`` and ``sentiment`` were
    declared and mounted but every payload that set them was rejected.
    """
    from domain.block_compiler import _schema_for_type

    assert _schema_for_type("enum", {}) == {"type": "string"}
    assert _schema_for_type("enum", {"enum": None}) == {"type": "string"}
    # An explicit empty set is a tightening meet with no survivors, not an open enum -
    # conflict detection reports it, so it compiles to what it says.
    assert _schema_for_type("enum", {"enum": []}) == {"type": "string", "enum": []}
    assert _schema_for_type("enum", {"enum": ["b", "a"]}) == {"type": "string", "enum": ["a", "b"]}


# ---------------------------------------------------------------------------
# Closed and open blocks
# ---------------------------------------------------------------------------


def _field(field_id: str, field_type: str = "string") -> Field:
    return Field(
        field_id=field_id,
        name=field_id,
        type=field_type,
        display_name=field_id,
        origin=Origin.SYSTEM,
    )


def _block_and_version(*, open_: bool, required: bool = False) -> tuple[Block, BlockVersion]:
    block = Block(block_id="blk-1", namespace="acme.notes", plane=Plane.ASSET, scope=Scope.ASSET)
    fields = [_field("fld-title"), _field("fld-count", "integer")]
    version = BlockVersion(
        block_id="blk-1",
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[
            BlockFieldReference(field_id="fld-title", name="title", required=required),
            BlockFieldReference(field_id="fld-count", name="count"),
        ],
        field_snapshot=fields,
        open=open_,
    )
    return block, version


def _validator(open_: bool, *, required: bool = False) -> Draft202012Validator:
    block, version = _block_and_version(open_=open_, required=required)
    return Draft202012Validator(compile_block_major(block, version))


def _errors(validator: Draft202012Validator, instance: dict) -> list[str]:
    return [e.message for e in validator.iter_errors(instance)]


def test_a_closed_block_refuses_a_key_it_does_not_name() -> None:
    validator = _validator(open_=False)
    assert _errors(validator, {"title": "x", "count": 2}) == []
    refused = _errors(validator, {"title": "x", "surprise": 1})
    assert refused and "surprise" in refused[0]


def test_the_closure_is_unevaluated_properties_never_additional_properties_false() -> None:
    block, version = _block_and_version(open_=False)
    artifact = compile_block_major(block, version)
    assert artifact["unevaluatedProperties"] is False
    assert artifact.get("additionalProperties") is not False
    assert artifact["$schema"] == COMPILED_SCHEMA_DIALECT


def test_the_stamp_is_declared_so_it_is_never_a_loose_key() -> None:
    for open_ in (False, True):
        validator = _validator(open_)
        assert _errors(validator, {BLOCK_STAMP: "acme.notes@1", "title": "x"}) == []
        assert _errors(validator, {BLOCK_STAMP: "acme.notes@2"}), "a wrong stamp must fail"


def test_an_open_block_accepts_loose_keys_beside_named_ones() -> None:
    validator = _validator(open_=True)
    assert _errors(validator, {"title": "x", "extra": "y", "nested": {"a": [1, 2]}}) == []


def test_an_open_block_still_enforces_its_named_fields() -> None:
    validator = _validator(open_=True)
    assert _errors(validator, {"count": "not-a-number", "extra": 1})
    assert _errors(_validator(open_=True, required=True), {"extra": 1})


@pytest.mark.parametrize("bad_key", ["1bad", "has space", "x" * 129, "_private", "a/b"])
def test_a_loose_key_must_match_the_key_pattern(bad_key: str) -> None:
    assert _errors(_validator(open_=True), {bad_key: 1})


def test_a_loose_key_at_the_longest_allowed_length_is_accepted() -> None:
    assert _errors(_validator(open_=True), {"a" + "b" * 127: 1}) == []


def test_a_value_carries_at_most_the_loose_key_limit() -> None:
    validator = _validator(open_=True)
    within = {f"k{i}": i for i in range(LOOSE_MAX_KEYS)}
    assert _errors(validator, within) == []
    over = {f"k{i}": i for i in range(LOOSE_MAX_KEYS + 1)}
    assert _errors(validator, over)


def _nested(levels: int) -> dict:
    """A loose key whose value nests ``levels`` objects deep, ending in a scalar."""
    value: object = 1
    for _ in range(levels):
        value = {"k": value}
    return {"loose": value}


def test_loose_keys_nest_at_most_the_depth_limit() -> None:
    validator = _validator(open_=True)
    # ``loose`` is depth 1, each object inside adds one. The deepest key holds a scalar.
    assert _errors(validator, _nested(LOOSE_MAX_DEPTH - 1)) == []
    assert _errors(validator, _nested(LOOSE_MAX_DEPTH))


def test_the_nesting_limit_applies_inside_arrays_too() -> None:
    validator = _validator(open_=True)
    deep: object = {"a": 1}
    for _ in range(LOOSE_MAX_DEPTH + 1):
        deep = [deep]
    assert _errors(validator, {"loose": deep})


def test_opening_or_closing_a_block_changes_the_artifact_hash() -> None:
    closed = compile_block_major(*_block_and_version(open_=False))
    opened = compile_block_major(*_block_and_version(open_=True))
    assert compute_artifact_hash(closed) != compute_artifact_hash(opened)


def test_every_block_is_the_value_of_its_own_namespace() -> None:
    """No root placement: the artifact has the block's properties at its top level, with no
    ``$ref`` into another block and no ``allOf`` placement."""
    artifact = compile_block_major(*_block_and_version(open_=False))
    assert set(artifact["properties"]) == {BLOCK_STAMP, "title", "count"}
    assert "allOf" not in artifact and "$defs" not in artifact


def test_a_block_with_no_fields_refuses_to_compile() -> None:
    block, version = _block_and_version(open_=False)
    empty = version.model_copy(update={"fields": [], "field_snapshot": []})
    with pytest.raises(ZeroResolvedFieldsError):
        compile_block_major(block, empty)
