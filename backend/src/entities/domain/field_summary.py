"""A type's field summary, as projected onto its catalog row — pure Python, no AWS imports.

Both publish events (``SchemaVersionPublished`` from the system seeder, ``BlockVersionPublished``
from the Blocks API) carry a summary of an entity or relationship type's fields — name,
declared type, closed vocabulary, and who may write it.
``project_schema_types`` stores it on the ``ENTITYTYPE#`` / ``RELTYPE#`` row, and three
readers use it without ever calling the Schema Service:

* the view validator and the wizard (an entity type's field NAMES and declared TYPES);
* the link path (a relationship type's edge fields, to check the values an edge carries);
* the relationship-type wire (``edgeFields``), so the link dialog can offer an input per
  editable edge field.

A row projected before the summary existed carries none. That is ``None`` — UNKNOWN — and
never an empty tuple, which would claim the type declares no fields and fail every binding.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FieldSummary:
    """One declared field of a type.

    ``type`` is the Schema Service's DECLARED type token (``string``, ``date``, ``enum``,
    ``geoPoint`` …), not the compiled JSON carrier type. ``allowed_values`` is the closed
    vocabulary in declared order, or ``None`` when the field has none.
    """

    name: str
    type: str
    display_name: str = ""
    allowed_values: tuple[str, ...] | None = None
    required: bool = False
    editable: bool = True
    system_defined: bool = False
    #: What a number field measures (``bytes``, ``ms``, ...), or ``None``. Only a display
    #: screen reads it, to format a value by type and unit.
    unit: str | None = None
    #: ``(value, locale, text)`` for each translated name of an enum value, in stored order.
    #: Flat triples so the summary stays hashable. Empty for any field but a closed enum.
    value_names: tuple[tuple[str, str, str], ...] = ()


def _value_names_from_row(raw: object) -> tuple[tuple[str, str, str], ...]:
    """``{value: {locale: text}}`` off a stored summary as flat triples; malformed entries drop."""
    if not isinstance(raw, dict):
        return ()
    triples: list[tuple[str, str, str]] = []
    for value, names in raw.items():
        if not isinstance(value, str) or not isinstance(names, dict):
            continue
        for locale, text in names.items():
            if isinstance(locale, str) and isinstance(text, str) and text:
                triples.append((value, locale, text))
    return tuple(triples)


def field_summaries_from_row(raw: object) -> tuple[FieldSummary, ...] | None:
    """The summary a catalog row carries, or ``None`` when it carries none.

    Read defensively, as every projection read is: an entry with no name or no type is
    dropped, and a value list that is not a list of strings is treated as no vocabulary.
    """
    if not isinstance(raw, list):
        return None
    summaries: list[FieldSummary] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        field_type = entry.get("type")
        if not isinstance(name, str) or not name or not isinstance(field_type, str):
            continue
        values = entry.get("allowed_values")
        vocabulary = (
            tuple(str(value) for value in values if isinstance(value, str) and value)
            if isinstance(values, list)
            else None
        )
        summaries.append(
            FieldSummary(
                name=name,
                type=field_type,
                display_name=str(entry.get("display_name") or name),
                allowed_values=vocabulary or None,
                required=bool(entry.get("required", False)),
                editable=bool(entry.get("editable", True)),
                system_defined=bool(entry.get("system_defined", False)),
                unit=entry.get("unit") if isinstance(entry.get("unit"), str) else None,
                value_names=_value_names_from_row(entry.get("value_names")),
            )
        )
    return tuple(summaries)


def field_summaries_for_row(raw: object) -> list[dict[str, Any]] | None:
    """The event's summary, coerced to the shape the catalog row stores.

    ``None`` when the event carried none (a scope no type catalog projects, or a producer
    that predates the summary) — the row then keeps no ``fields`` attribute at all, which
    reads back as unknown. Keys with no value are left out rather than stored as nulls.
    """
    parsed = field_summaries_from_row(raw)
    if parsed is None:
        return None
    rows: list[dict[str, Any]] = []
    for summary in parsed:
        row: dict[str, Any] = {
            "name": summary.name,
            "type": summary.type,
            "display_name": summary.display_name,
            "required": summary.required,
            "editable": summary.editable,
            "system_defined": summary.system_defined,
        }
        if summary.allowed_values:
            row["allowed_values"] = list(summary.allowed_values)
        if summary.unit:
            row["unit"] = summary.unit
        if summary.value_names:
            names: dict[str, dict[str, str]] = {}
            for value, locale, text in summary.value_names:
                names.setdefault(value, {})[locale] = text
            row["value_names"] = names
        rows.append(row)
    return rows
