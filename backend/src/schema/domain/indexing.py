"""Index flags on a block: what a field may be indexed for, and the in-place turn-on rule.

``searchable``, ``filterable`` and ``sortable`` are block settings kept per field NAME in the
block's config row (``BlockConfig.indexing``), outside the version. They are turn-on only: a
mapping never loses a path, so a flag that is on stays on. A field's creation-time capability
floor is the default (what is on before any setting names the field); the ceiling is what the
field's type and index level can deliver (``capability.py`` rungs plus the type table below).

Pure functions, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from domain.capability import RUNG_FLAT, capabilities_for_rung, rung_for_field_type
from domain.errors import (
    IndexingFieldUnknownError,
    IndexingNotAllowedError,
    IndexingTurnOffRefusedError,
    SchemaValidationError,
)
from domain.mapping_generator import array_item_type
from domain.records import BlockFieldReference, Field, IndexFlags

__all__ = [
    "INDEX_FLAGS",
    "effective_flags",
    "flag_ceiling",
    "merge_indexing",
]

#: The three flags, in the order they are written and reported.
INDEX_FLAGS: tuple[str, ...] = ("searchable", "filterable", "sortable")

_TEXT_TYPES = frozenset({"string", "text", "enum"})
#: Types with no typed leaf to index: their sub-shape is platform-fixed or stored only.
_STRUCTURAL_TYPES = frozenset(
    {"object", "timecode", "timerange", "boundingBox", "reference", "openMap"}
)
_SORTABLE_EXCLUDED = _STRUCTURAL_TYPES | {"array"}


def flag_ceiling(field_type: str, item_type: str | None = None) -> dict[str, bool]:
    """Which flags a field of ``field_type`` can ever carry.

    ``openMap`` sits on the flat rung, whose ceiling is word search only. A structural type has
    no typed path at all. An array is indexed as its item, so it takes the item's ceiling for
    ``searchable`` and ``filterable`` and is never sortable. Free-text search needs a text-like
    type; filter and sort need a typed leaf.
    """
    if field_type == "openMap" or rung_for_field_type(field_type) == RUNG_FLAT:
        return {k: capabilities_for_rung(RUNG_FLAT)[k] for k in INDEX_FLAGS}
    base = item_type if field_type == "array" and item_type else field_type
    if base in _STRUCTURAL_TYPES or base == "array":
        return {"searchable": False, "filterable": False, "sortable": False}
    return {
        "searchable": base in _TEXT_TYPES,
        "filterable": True,
        "sortable": field_type not in _SORTABLE_EXCLUDED,
    }


def effective_flags(floor: Any, stored: IndexFlags | None) -> dict[str, bool]:
    """A field's flags now: its creation-time floor, plus whatever the block setting turned on."""
    return {
        name: bool(getattr(floor, name, False)) or bool(stored and getattr(stored, name))
        for name in INDEX_FLAGS
    }


def merge_indexing(
    *,
    current: Mapping[str, IndexFlags],
    submitted: Mapping[str, Any],
    references: list[BlockFieldReference],
    snapshot: list[Field],
) -> dict[str, IndexFlags]:
    """The ``indexing`` map after a PATCH, validated against the live version.

    ``submitted`` is ``{field name: {flag: bool}}``. Flags a field's entry omits are unchanged
    and fields the PATCH does not name keep their entry. Raises, naming the field and flag:

    * ``SCHEMA-077`` a name the live version does not have;
    * ``SCHEMA-078`` a flag the field's type or index level cannot allow (turning it on);
    * ``SCHEMA-079`` a flag that is on set to off.
    """
    by_id = {record.field_id: record for record in snapshot}
    named = {ref.name: by_id[ref.field_id] for ref in references if ref.field_id in by_id}
    merged: dict[str, IndexFlags] = {name: flags.model_copy() for name, flags in current.items()}
    for name, entry in submitted.items():
        record = named.get(name)
        if record is None:
            raise IndexingFieldUnknownError(
                f"indexing names {name!r}, which is not a field of the live version. "
                "Only a field the block names can be indexed (SCHEMA-077)."
            )
        if not isinstance(entry, Mapping):
            raise SchemaValidationError(
                f"indexing.{name} must be an object of flags.", field="indexing"
            )
        unknown = sorted(set(entry) - set(INDEX_FLAGS))
        if unknown:
            raise SchemaValidationError(
                f"indexing.{name} has unknown flag {', '.join(unknown)}; "
                f"expected {', '.join(INDEX_FLAGS)}.",
                field="indexing",
            )
        ceiling = flag_ceiling(record.type, array_item_type(record.constraints))
        now = effective_flags(record.capability_floor, merged.get(name))
        flags = merged.get(name, IndexFlags()).model_copy()
        for flag, wanted in entry.items():
            if not isinstance(wanted, bool):
                raise SchemaValidationError(
                    f"indexing.{name}.{flag} must be true or false.", field="indexing"
                )
            if wanted and not now[flag]:
                if not ceiling[flag]:
                    raise IndexingNotAllowedError(
                        f"{name!r} is a {record.type} field and cannot be {flag}: its type "
                        "or index level does not allow it (SCHEMA-078)."
                    )
                setattr(flags, flag, True)
            elif not wanted and now[flag]:
                raise IndexingTurnOffRefusedError(
                    f"{name!r} is already {flag}, and a flag is never turned off in place "
                    "because an index mapping only grows. Leave the field out of a new major "
                    "or name a new field (SCHEMA-079)."
                )
        if any(getattr(flags, f) for f in INDEX_FLAGS):
            merged[name] = flags
    return merged
