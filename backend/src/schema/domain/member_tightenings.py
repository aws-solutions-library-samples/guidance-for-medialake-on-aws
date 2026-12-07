"""Block-member tightenings — a block narrowing a field it includes by reference.

A :class:`~domain.records.BlockFieldReference` carries ``tightenings``: the block's own
narrowing of a shared catalog field, under the block-local name. They were accepted by
``POST …/versions``, stored and hashed, and then **ignored by resolution** — only a
MOUNT's tightenings reached the compiled artifact. A block that closed an open enum
(``storyType`` to the eleven values a Story lane means) therefore compiled to a plain
string and validated every value, which reads as a working vocabulary and enforces none.

This module is what makes them real:

* :func:`validate_member_tightenings` runs at **publish**, where the field records are
  loaded, so the checks can be semantic: only narrowable keys, an enum only on an enum
  field, and a narrowing that genuinely narrows (a subset of a closed vocabulary, a bound
  inside the field's own).
* :func:`member_constraints` is what the path resolver applies before any mount's
  tightening, so the block's narrowing is the floor every mount narrows from.

Why narrowing a field in the BLOCK rather than closing it in the CATALOG: one catalog
field is shared by every block that includes it, and ``storyType`` means something
different on a news lane and a sports lane. The block is where "this lane's vocabulary"
lives, and a block major is immutable, so a vocabulary change is a visible new major.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from domain.errors import SchemaValidationError
from domain.records import BlockFieldReference, Field

__all__ = ["member_constraints", "validate_member_tightenings"]

#: Keys a block member may narrow. ``required`` is deliberately absent: a member already
#: has its own ``required`` flag, and two spellings of one fact would disagree.
_MEMBER_NARROWABLE_KEYS: frozenset[str] = frozenset(
    {
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
    }
)

#: For each lower/upper bound, which direction is "narrower".
_FLOORS = ("minimum", "minLength", "minItems")
_CEILINGS = ("maximum", "maxLength", "maxItems")


def member_constraints(field: Field, tightening: dict[str, Any] | None) -> dict[str, Any]:
    """The field's constraints as this block member narrows them.

    Publish has already validated the narrowing (:func:`validate_member_tightenings`), so
    this overlays it: the member's enum IS the vocabulary (a subset when the field was
    closed, the whole vocabulary when the field was open), and its bounds replace the
    field's looser ones.
    """
    merged = dict(field.constraints or {})
    for key, value in (tightening or {}).items():
        if key in _MEMBER_NARROWABLE_KEYS:
            merged[key] = list(value) if key == "enum" else value
    return merged


def validate_member_tightenings(
    references: Iterable[BlockFieldReference], fields: Iterable[Field]
) -> None:
    """Refuse a member tightening that would not be an honest narrowing.

    Raises:
        SchemaValidationError: an unknown key; an enum on a non-enum field, empty, with
            duplicates or non-string values, or naming a value the field's closed
            vocabulary does not have; a bound looser than the field's own.
    """
    by_id = {field.field_id: field for field in fields}
    for reference in references:
        tightening = reference.tightenings or {}
        if not tightening:
            continue
        field = by_id.get(reference.field_id)
        if field is None:  # the caller reports a missing field on its own terms
            continue
        where = f"member {reference.name!r} ({reference.field_id})"
        declared = field.constraints or {}
        for key, value in tightening.items():
            if key == "required":
                raise SchemaValidationError(
                    f"{where} sets 'required' inside tightenings. A member carries its own "
                    "`required` flag; set that instead, so the fact has one spelling.",
                    field="tightenings",
                )
            if key not in _MEMBER_NARROWABLE_KEYS:
                raise SchemaValidationError(
                    f"{where} tightens {key!r}. A block member may narrow an enum, a bound "
                    f"or a pattern ({', '.join(sorted(_MEMBER_NARROWABLE_KEYS))}); anything "
                    "else changes the field and needs a new catalog field.",
                    field="tightenings",
                )
            if key == "enum":
                _validate_enum(where, field, declared.get("enum"), value)
            elif key in _FLOORS or key in _CEILINGS:
                _validate_bound(where, key, declared.get(key), value)


def _validate_enum(where: str, field: Field, declared: Any, value: Any) -> None:
    if field.type != "enum":
        raise SchemaValidationError(
            f"{where} narrows an enum on a {field.type!r} field. Only an enum field has a "
            "vocabulary to narrow.",
            field="tightenings",
        )
    if not isinstance(value, list) or not value:
        raise SchemaValidationError(
            f"{where} narrows the vocabulary to {value!r}. It must be a non-empty list: an "
            "empty vocabulary admits nothing and makes the field unwritable.",
            field="tightenings",
        )
    if not all(isinstance(v, str) and v for v in value):
        raise SchemaValidationError(
            f"{where} lists a vocabulary value that is not a non-empty string.",
            field="tightenings",
        )
    if len(set(value)) != len(value):
        raise SchemaValidationError(f"{where} lists a vocabulary value twice.", field="tightenings")
    if isinstance(declared, list):
        outside = [v for v in value if v not in declared]
        if outside:
            raise SchemaValidationError(
                f"{where} admits {outside}, which the field's closed vocabulary does not "
                "have. A member may only narrow a closed vocabulary, never widen it.",
                field="tightenings",
            )


def _validate_bound(where: str, key: str, declared: Any, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SchemaValidationError(f"{where} sets {key!r} to a non-number.", field="tightenings")
    if declared is None:
        return
    looser = value < declared if key in _FLOORS else value > declared
    if looser:
        raise SchemaValidationError(
            f"{where} sets {key!r} to {value}, looser than the field's own {declared}. A "
            "member may only narrow a bound.",
            field="tightenings",
        )
