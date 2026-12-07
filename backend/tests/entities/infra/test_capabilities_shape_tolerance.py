"""The capabilities reader handles both artifact shapes.

`x-medialake-capabilities` is carried by two compilers with **different keys**. V1's
`compiler.py` keys it by field NAME; V2's `block_compiler.py` keys it by `(blockId, fieldId)` —
`"blk-…:fld-…"` — because a block mounted twice must yield one entry, which is also why a mount
may not tighten a capability flag: there is one slot for the answer.

**A name lookup finds nothing in a V2 artifact, and the fallback does not save it.** The reader
fell back to `properties[name]["type"]`, but V2 properties are `$ref`s into `$defs`, so
`spec["type"]` is absent too. The result on a V2 artifact would be an **empty declared-type
map** — every map binding and every timeline binding unvalidated, silently,
because an absent declared type reads exactly like an unbound field.

That is reachable: `POST /compositions/resolve` returns a V2 artifact, so a
consumer can now be handed one.

**Indexed by the entry's own `name`, which both shapes carry.** That is shape-tolerant without a
version flag — and there is no version flag to branch on, because V2 keeps nothing backwards
compatible, so there is no `shapeVersion` field and deliberately never will be.
"""

from __future__ import annotations

import pytest
from infra.semantic_resolution import _capabilities_by_name, _field_set_from_compiled


def _v1_artifact() -> dict:
    """V1's shape: capabilities keyed by name, properties carrying a lowered `type`."""
    return {
        "properties": {
            "location": {"type": "object"},
            "capturedAt": {"type": "string", "format": "date"},
        },
        "x-medialake-capabilities": {
            "location": {"name": "location", "fieldType": "geoPoint"},
            "capturedAt": {"name": "capturedAt", "fieldType": "datetime"},
        },
    }


def _v2_artifact() -> dict:
    """V2's shape: capabilities keyed `blockId:fieldId`, properties as `$ref`s."""
    return {
        "properties": {
            "location": {"$ref": "#/$defs/blk-geo"},
            "capturedAt": {"$ref": "#/$defs/blk-time"},
        },
        "$defs": {
            "blk-geo": {"type": "object"},
            "blk-time": {"type": "object"},
        },
        "x-medialake-capabilities": {
            "blk-geo:fld-1111": {
                "blockId": "blk-geo",
                "fieldId": "fld-1111",
                "name": "location",
                "fieldType": "geoPoint",
            },
            "blk-time:fld-2222": {
                "blockId": "blk-time",
                "fieldId": "fld-2222",
                "name": "capturedAt",
                "fieldType": "datetime",
            },
        },
    }


class TestBothShapesResolveDeclaredTypes:
    def test_the_v1_shape_still_works(self):
        """The regression guard. V1 is what every deployed consumer reads today."""
        field_set = _field_set_from_compiled(_v1_artifact())
        assert field_set is not None
        assert field_set.types["location"] == "geoPoint"
        assert field_set.types["capturedAt"] == "datetime"

    def test_the_v2_shape_now_resolves(self):
        """Before the fix this returned an empty `types` map: the name lookup missed the
        `blockId:fieldId` key, and the `properties` fallback found a `$ref` with no `type`."""
        field_set = _field_set_from_compiled(_v2_artifact())
        assert field_set is not None
        assert field_set.types["location"] == "geoPoint"
        assert field_set.types["capturedAt"] == "datetime"

    def test_the_declared_type_wins_over_the_lowered_property_type(self):
        """The reason this reader exists at all. The compiler lowers `geoPoint` to
        `{"type": "object"}` and `date` to `{"type": "string", "format": "date"}`, so a validator
        reading `properties[name]["type"]` sees `object`/`string` and concludes every map and
        every timeline is mis-bound."""
        field_set = _field_set_from_compiled(_v1_artifact())
        assert field_set is not None
        assert field_set.types["location"] == "geoPoint"  # not "object"
        assert field_set.types["capturedAt"] == "datetime"  # not "string"

    def test_a_v2_artifact_without_the_fix_would_have_been_silently_empty(self):
        """States the failure mode as a fact rather than a claim.

        A name-keyed lookup over V2's map finds nothing, and V2's properties carry no `type` — so
        the pre-fix path yields no declared types at all. Silent, because an absent declared type
        is indistinguishable from an unbound field.
        """
        artifact = _v2_artifact()
        raw = artifact["x-medialake-capabilities"]
        assert raw.get("location") is None, "V2 does not key by name"
        assert "type" not in artifact["properties"]["location"], "V2 properties are $refs"

    def test_names_come_from_properties_not_from_capabilities(self):
        """`names` is the field set the view may bind; it is the artifact's own property list.

        Sourced from `properties` rather than from the capabilities map so a capabilities entry
        for a field the artifact does not expose cannot invent a bindable name.
        """
        artifact = _v2_artifact()
        artifact["x-medialake-capabilities"]["blk-ghost:fld-9999"] = {
            "blockId": "blk-ghost",
            "fieldId": "fld-9999",
            "name": "notInProperties",
            "fieldType": "string",
        }
        field_set = _field_set_from_compiled(artifact)
        assert field_set is not None
        assert "notInProperties" not in field_set.names

    def test_an_artifact_with_no_properties_is_none_not_empty(self):
        """`None` and "no fields" are different answers: treating an artifact without a property
        map as having no fields would fail every binding rather than skipping the check."""
        assert _field_set_from_compiled({"x-medialake-capabilities": {}}) is None
        assert _field_set_from_compiled({"properties": {}}) is None


class TestTheNameIndex:
    def test_a_v2_entry_is_indexed_by_its_name_attribute(self):
        indexed = _capabilities_by_name(
            {"blk-a:fld-b": {"blockId": "blk-a", "fieldId": "fld-b", "name": "codec"}}
        )
        assert set(indexed) == {"codec"}

    def test_a_v1_entry_is_indexed_by_the_same_name(self):
        indexed = _capabilities_by_name({"codec": {"name": "codec", "fieldType": "string"}})
        assert set(indexed) == {"codec"}

    def test_an_entry_with_no_name_falls_back_to_its_key(self):
        """So a hand-built or older map still resolves rather than silently contributing
        nothing — an entry dropped for a missing attribute is a capability that reads as absent.
        """
        indexed = _capabilities_by_name({"codec": {"fieldType": "string"}})
        assert set(indexed) == {"codec"}

    def test_the_first_entry_wins_on_a_duplicate_name(self):
        """Two blocks mounted at different paths can legitimately declare the same leaf name, and
        this validator addresses fields by BARE name. First-wins is stable given the compiler's
        sorted emission; last-wins would make the answer depend on mount order.
        """
        indexed = _capabilities_by_name(
            {
                "blk-a:fld-1": {"name": "duration", "fieldType": "number"},
                "blk-b:fld-2": {"name": "duration", "fieldType": "timecode"},
            }
        )
        assert indexed["duration"]["fieldType"] == "number"

    @pytest.mark.parametrize("raw", [None, [], "", 0, {"k": "not-a-dict"}, {"k": None}])
    def test_a_malformed_map_yields_an_empty_index_rather_than_raising(self, raw):
        """This runs inside a view-save path. Raising on a malformed artifact would turn a
        schema-service oddity into a failed save; an empty index degrades to "no declared types",
        which the caller already handles."""
        assert _capabilities_by_name(raw) == {}

    def test_it_does_not_require_a_shape_version(self):
        """V2 keeps nothing backwards compatible, so there is no `shapeVersion` to branch on
        and deliberately never will be. Indexing on a field both shapes carry is what makes the
        reader shape-tolerant without one."""
        import inspect

        source = inspect.getsource(_capabilities_by_name)
        for forbidden in ("shapeVersion", "shape_version", "version =="):
            assert forbidden not in source
