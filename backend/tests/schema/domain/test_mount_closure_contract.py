"""The compiled artifact's mount-site closure contract.

WHY THIS FILE EXISTS
--------------------
The design flagged two compiler mechanics as needing a test against the
validator the consumer side actually runs rather than against the spec, because
"real validators diverge on annotation-elimination edge cases":

* **0.3** — where must ``unevaluatedProperties: false`` be emitted so that it
  genuinely closes a mounted block?
* **0.4** — does ``"_block": {"const": ...}`` inside the ``$defs`` entry survive
  that closure, or do two of the design's own proposals collide?

The spike was run against ``jsonschema.Draft202012Validator`` — the validator
``assets/domain/schema_validator.py`` and ``entities/domain/schema_validator.py``
both instantiate, pinned ``jsonschema>=4.26,<5`` by the ``domain-assets`` layer.

WHAT IT FOUND, AND WHY THE NEGATIVE CASE IS THE POINT
----------------------------------------------------
``unevaluatedProperties`` applies to the instance location where it appears, and
an **array is not an object**. So emitting it as a sibling of ``items`` on the
array schema — which is the shape the design's example originally drew —
is a **silent no-op**: every unknown property inside every array item is
accepted, and nothing errors. For a ``cardinality: many`` mount that is exactly
the fail-open the closure exists to prevent, and it is invisible without a
negative test. ``test_closure_on_the_array_schema_is_a_noop`` is therefore not a
curiosity; it is the regression guard, and it must keep asserting that the wrong
shape fails open so that nobody "simplifies" the compiler back into it.

THE DECISION (0.3), stated as the compiler must emit it
-------------------------------------------------------
Closure is emitted on **the object schema the block itself occupies**:

* ``cardinality: one``   → sibling of the ``$ref`` at the mount
* ``cardinality: many``  → **inside ``items``**, sibling of the ``$ref``
* root mount (``path: ""``) → ``allOf: [{$ref}]`` plus closure at the root

An ``allOf: [{$ref}]`` wrapper works identically to the bare ``$ref`` sibling
(``test_allof_wrapper_is_equivalent_for_cardinality_one``). The bare sibling is
preferred because it is one level shallower and OpenAPI 3.1 permits ``$ref``
siblings, so the same shape survives publication (the third trap).

THE ANSWER (0.4)
----------------
``_block`` **survives**. It is declared in the ``$defs`` entry's ``properties``
and the ``$ref`` is applied at the same instance location, so the annotation
marks it evaluated before ``unevaluatedProperties`` runs. The two proposals do
not collide. The ``const`` additionally makes a wrong stamp a *validation*
failure rather than a convention violation
(``test_block_const_rejects_a_wrong_major``), which is what lets the grouping code treat the
stamp as trustworthy for capability joins and error grouping.
"""

from typing import Any

import pytest
from jsonschema import Draft202012Validator

# --------------------------------------------------------------------------- #
# Fixture bodies — one block per cardinality shape, plus a root spine block.
# `ext` is the extension slot: an open region that must stay open.
# --------------------------------------------------------------------------- #

BLOCK_AUDIO = "technical.audio@3"
BLOCK_GENERAL = "technical.general@1"
BLOCK_BASE = "descriptive.base@1"

DEFS: dict[str, Any] = {
    BLOCK_AUDIO: {
        "type": "object",
        "properties": {
            "_block": {"const": BLOCK_AUDIO},
            "sampling_rate": {"type": "integer"},
            "channels": {"type": "integer"},
            # openMap -> flat_object. Declared, so the slot itself is evaluated;
            # its CONTENTS are a separate instance location and stay open.
            "ext": {"type": "object"},
        },
    },
    BLOCK_GENERAL: {
        "type": "object",
        "properties": {
            "_block": {"const": BLOCK_GENERAL},
            "duration_seconds": {"type": "number"},
        },
    },
    BLOCK_BASE: {
        "type": "object",
        "properties": {
            "_block": {"const": BLOCK_BASE},
            "title": {"type": "string"},
        },
    },
}


def _artifact(
    *,
    properties: dict[str, Any] | None = None,
    allof: list[dict[str, Any]] | None = None,
    close_root: bool = False,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:medialake:composition:cmp-test:major:1",
        "type": "object",
        "$defs": DEFS,
    }
    if allof:
        doc["allOf"] = allof
    if properties:
        doc["properties"] = properties
    if close_root:
        doc["unevaluatedProperties"] = False
    return doc


def _errors(schema: dict[str, Any], instance: Any) -> list[str]:
    """Validator names of every failure, sorted by instance location."""
    validator = Draft202012Validator(schema)
    return [
        str(e.validator)
        for e in sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))
    ]


def _is_valid(schema: dict[str, Any], instance: Any) -> bool:
    return not _errors(schema, instance)


# --------------------------------------------------------------------------- #
# The three emitted shapes
# --------------------------------------------------------------------------- #

CARDINALITY_ONE = _artifact(
    properties={
        "technical": {
            "type": "object",
            "properties": {
                "general": {
                    "$ref": f"#/$defs/{BLOCK_GENERAL}",
                    "unevaluatedProperties": False,
                }
            },
        }
    }
)

CARDINALITY_ONE_VIA_ALLOF = _artifact(
    properties={
        "technical": {
            "type": "object",
            "properties": {
                "general": {
                    "allOf": [{"$ref": f"#/$defs/{BLOCK_GENERAL}"}],
                    "unevaluatedProperties": False,
                }
            },
        }
    }
)

CARDINALITY_MANY = _artifact(
    properties={
        "technical": {
            "type": "object",
            "properties": {
                "audio": {
                    "type": "array",
                    "items": {
                        "$ref": f"#/$defs/{BLOCK_AUDIO}",
                        "unevaluatedProperties": False,
                    },
                }
            },
        }
    }
)

#: The WRONG shape, kept as a regression guard. Closure sits on the array.
CARDINALITY_MANY_CLOSED_ON_ARRAY = _artifact(
    properties={
        "technical": {
            "type": "object",
            "properties": {
                "audio": {
                    "type": "array",
                    "items": {"$ref": f"#/$defs/{BLOCK_AUDIO}"},
                    "unevaluatedProperties": False,
                }
            },
        }
    }
)

ROOT_MOUNT = _artifact(
    allof=[{"$ref": f"#/$defs/{BLOCK_BASE}"}],
    properties={
        "technical": {
            "type": "object",
            "properties": {
                "general": {
                    "$ref": f"#/$defs/{BLOCK_GENERAL}",
                    "unevaluatedProperties": False,
                }
            },
        }
    },
    close_root=True,
)


# --------------------------------------------------------------------------- #
# 0.3 — closure placement
# --------------------------------------------------------------------------- #


class TestCardinalityOne:
    """A single mounted block closes when closure is a `$ref` sibling."""

    good = {"technical": {"general": {"_block": BLOCK_GENERAL, "duration_seconds": 12.5}}}
    rogue = {
        "technical": {"general": {"_block": BLOCK_GENERAL, "duration_seconds": 12.5, "sneaky": 1}}
    }

    def test_declared_properties_and_the_stamp_validate(self) -> None:
        assert _is_valid(CARDINALITY_ONE, self.good)

    def test_undeclared_property_is_rejected(self) -> None:
        assert "unevaluatedProperties" in _errors(CARDINALITY_ONE, self.rogue)

    def test_allof_wrapper_is_equivalent_for_cardinality_one(self) -> None:
        """Both shapes work, so the compiler may pick the shallower one."""
        assert _is_valid(CARDINALITY_ONE_VIA_ALLOF, self.good)
        assert "unevaluatedProperties" in _errors(CARDINALITY_ONE_VIA_ALLOF, self.rogue)


class TestCardinalityMany:
    """A `many` mount closes only INSIDE `items`."""

    good = {
        "technical": {"audio": [{"_block": BLOCK_AUDIO, "sampling_rate": 48000, "channels": 2}]}
    }
    rogue = {"technical": {"audio": [{"_block": BLOCK_AUDIO, "sampling_rate": 48000, "sneaky": 1}]}}

    def test_declared_properties_and_the_stamp_validate(self) -> None:
        assert _is_valid(CARDINALITY_MANY, self.good)

    def test_undeclared_property_inside_an_item_is_rejected(self) -> None:
        assert "unevaluatedProperties" in _errors(CARDINALITY_MANY, self.rogue)

    def test_closure_on_the_array_schema_is_a_noop(self) -> None:
        """THE TRAP. `unevaluatedProperties` on an array does nothing.

        This asserts the wrong shape **fails open**, which is what makes it
        dangerous and why the compiler must never emit it. If this test ever
        starts failing because the rogue instance is rejected, a validator
        upgrade changed the semantics and the compiler's shape can be revisited
        — but until then, closure belongs inside `items`.
        """
        assert _is_valid(CARDINALITY_MANY_CLOSED_ON_ARRAY, self.rogue), (
            "closure on the array schema unexpectedly rejected an undeclared "
            "property — re-check placement decision against this validator"
        )


class TestRootMount:
    """A root mount (`path: ''`) arrives via `allOf`, so closure sits at the root."""

    good = {
        "_block": BLOCK_BASE,
        "title": "Q3 earnings call",
        "technical": {"general": {"_block": BLOCK_GENERAL, "duration_seconds": 1284.5}},
    }

    def test_root_spine_plus_nested_mount_validates(self) -> None:
        assert _is_valid(ROOT_MOUNT, self.good)

    def test_undeclared_root_property_is_rejected(self) -> None:
        rogue = dict(self.good, rogue="x")
        assert "unevaluatedProperties" in _errors(ROOT_MOUNT, rogue)

    def test_a_nested_mount_does_not_trip_root_closure(self) -> None:
        """`technical` is declared under `properties`, so it is evaluated.

        Root closure and nested mounts coexist; if this regresses, every asset
        with metadata fails validation at once.
        """
        assert _is_valid(ROOT_MOUNT, self.good)


# --------------------------------------------------------------------------- #
# 0.4 — the `_block` const under closure
# --------------------------------------------------------------------------- #


class TestBlockStampUnderClosure:
    """The block stamp and the mount-site closure do not collide."""

    @pytest.mark.parametrize(
        ("schema", "instance"),
        [
            (CARDINALITY_ONE, {"technical": {"general": {"_block": BLOCK_GENERAL}}}),
            (CARDINALITY_MANY, {"technical": {"audio": [{"_block": BLOCK_AUDIO}]}}),
            (ROOT_MOUNT, {"_block": BLOCK_BASE}),
        ],
        ids=["cardinality-one", "cardinality-many", "root-mount"],
    )
    def test_stamp_survives_closure(self, schema: dict[str, Any], instance: Any) -> None:
        assert _is_valid(schema, instance)

    def test_block_const_rejects_a_wrong_major(self) -> None:
        """The stamp is enforced, not merely conventional.

        A document stamped with a major the composition does not mount fails on
        `const`. That is what lets capability joins and validation-error
        grouping trust `_block`.
        """
        wrong = {"technical": {"audio": [{"_block": "technical.audio@2", "sampling_rate": 48000}]}}
        assert "const" in _errors(CARDINALITY_MANY, wrong)

    def test_missing_stamp_is_not_itself_an_error(self) -> None:
        """`_block` is declared, not `required`, at the block level.

        Stamping is the writer's job; closure does not silently make
        it mandatory. Recorded so a future `required: [_block]` is a deliberate
        decision rather than an accident of this shape.
        """
        assert _is_valid(CARDINALITY_MANY, {"technical": {"audio": [{"sampling_rate": 48000}]}})


# --------------------------------------------------------------------------- #
# Consequences worth pinning in the same place
# --------------------------------------------------------------------------- #


class TestExtensionSlotStaysOpen:
    """The extension slot must survive mount-site closure, or extensions are dead."""

    def test_arbitrary_keys_inside_the_slot_are_accepted(self) -> None:
        instance = {
            "technical": {
                "audio": [
                    {
                        "_block": BLOCK_AUDIO,
                        "sampling_rate": 48000,
                        "ext": {
                            "_block": "acme.audio-ext@1",
                            "loudnessLufs": -23.0,
                            "whateverTenantAdded": "goes",
                        },
                    }
                ]
            }
        }
        assert _is_valid(CARDINALITY_MANY, instance)

    def test_the_slot_key_itself_must_be_declared(self) -> None:
        """An UNdeclared slot name is still closed out.

        Openness is schema-declared — a tenant cannot invent a second
        slot by writing to a name the block never declared.
        """
        instance = {"technical": {"audio": [{"_block": BLOCK_AUDIO, "undeclared_slot": {"a": 1}}]}}
        assert "unevaluatedProperties" in _errors(CARDINALITY_MANY, instance)


class TestCapabilitiesExtensionIsInert:
    """`x-medialake-capabilities` must not affect validation."""

    def test_artifact_with_capabilities_still_validates_data(self) -> None:
        with_caps = dict(CARDINALITY_MANY)
        with_caps["x-medialake-capabilities"] = {
            f"{BLOCK_AUDIO}:fld-sys-audio-sampling-rate": {
                "editable": False,
                "sortable": True,
                "filterable": True,
            }
        }
        assert _is_valid(with_caps, TestCardinalityMany.good)

    def test_the_artifact_is_itself_a_legal_2020_12_schema(self) -> None:
        for shape in (CARDINALITY_ONE, CARDINALITY_MANY, ROOT_MOUNT):
            Draft202012Validator.check_schema(shape)
