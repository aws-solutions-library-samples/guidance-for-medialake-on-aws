"""Turn one reconcile's mapped, flagged paths into field bindings. Pure: no AWS imports.

A mapping alone does not make a field searchable. ``query_builder`` resolves every clause
through a binding, so a field with a perfect mapping and no binding is unreachable, and a
profile that enables it degrades with ``FIELD_NOT_ENABLED`` rather than querying it.

**Operations are derived from the MAPPING the index holds, not from the declared
capability.** An operation is enabled only when the mapping can serve it: a field declared
sortable whose target has no doc-valued form would otherwise advertise a sort that is
silently ignored. The mapping says whether a ``.keyword`` sub-field exists; nothing else
can, which is why each operation's physical field is stored verbatim rather than computed by
appending ``.keyword``.

**Only a path the index maps is bound.** The caller reads the field mappings from the
tenant's read alias, and a path absent from that read is skipped this run; the next
reconcile binds it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from domain.field_binding import FieldBinding, Operation

__all__ = [
    "EXACT_MAPPING_TYPES",
    "bindings_for_kind",
    "flagged_by_kind",
    "operations_for",
    "physical_path",
    "same_binding",
]

#: Where a block path's values are indexed: under the baseline's ``metadata`` object.
_METADATA = "metadata"

#: Mapping types that carry an exact, doc-valued term at the field itself. ``text`` does
#: not: it is analysed, so it gains the exact operations only through a ``.keyword``
#: sub-field.
EXACT_MAPPING_TYPES = frozenset(
    {
        "keyword",
        "boolean",
        "byte",
        "short",
        "integer",
        "long",
        "float",
        "double",
        "half_float",
        "scaled_float",
        "date",
        "date_nanos",
        "ip",
    }
)

#: The exact-term operations, which share one precondition: a doc-valued target.
_EXACT_OPERATIONS = (Operation.FILTER, Operation.FACET, Operation.SORT, Operation.EXACT_LOOKUP)


def physical_path(path_key: str) -> str:
    """The indexed field of a flagged ``namespace.path`` key: ``metadata.{key}``."""
    return f"{_METADATA}.{path_key}"


def operations_for(path: str, spec: Mapping[str, Any]) -> dict[Operation, str]:
    """Which operations this physical mapping can serve, and against which path.

    Empty for a shape that can serve nothing — ``flat_object`` (one entry however many
    keys, no per-key term) and ``object`` (a container, not a value). An absent operation
    means no clause, which keeps a profile from advertising a control that returns nothing.
    """
    mapping_type = spec.get("type")
    operations: dict[Operation, str] = {}
    if mapping_type == "text":
        operations[Operation.KEYWORD] = path
        operations[Operation.HIGHLIGHT] = path
        if "keyword" in (spec.get("fields") or {}):
            exact_path = f"{path}.keyword"
            for operation in _EXACT_OPERATIONS:
                operations[operation] = exact_path
            operations[Operation.SUGGEST] = exact_path
    elif mapping_type in EXACT_MAPPING_TYPES:
        for operation in _EXACT_OPERATIONS:
            operations[operation] = path
        if mapping_type == "keyword":
            # Suggestion needs a term to prefix-match; a number or date has none that
            # reads as a suggestion to a person.
            operations[Operation.SUGGEST] = path
    return operations


def flagged_by_kind(flagged_paths: Mapping[str, Any]) -> dict[str, dict[str, Mapping[str, Any]]]:
    """``{kind: {path_key: entry}}`` of the flagged paths that name a catalog field.

    A path with no ``field_id`` is skipped rather than given a derived one: an invented id
    is never a minted id, and a profile bound to it would be disconnected from Schema while
    still appearing to work.
    """
    grouped: dict[str, dict[str, Mapping[str, Any]]] = {}
    for path_key, entry in flagged_paths.items():
        if not isinstance(entry, Mapping) or not entry.get("field_id") or not entry.get("kind"):
            continue
        grouped.setdefault(str(entry["kind"]), {})[str(path_key)] = entry
    return grouped


def bindings_for_kind(
    flagged: Mapping[str, Mapping[str, Any]],
    mapped: Mapping[str, Mapping[str, Any]],
    *,
    projection: str,
    revision: int,
) -> list[FieldBinding]:
    """One binding per flagged path the index maps.

    Args:
        flagged: ``{path_key: entry}`` of one kind (:func:`flagged_by_kind`).
        mapped: ``{physical path: {leaf: spec}}`` from the read alias's field mappings;
            a path absent here is not mapped yet and is not bound.
        projection: The channel id the bindings serve (``asset``...).
        revision: The binding revision being minted.
    """
    bindings: list[FieldBinding] = []
    for path_key, entry in sorted(flagged.items()):
        path = physical_path(path_key)
        leaf = mapped.get(path)
        if not leaf:
            continue
        spec = next(iter(leaf.values()), {}) if isinstance(leaf, Mapping) else {}
        operations = operations_for(path, spec if isinstance(spec, Mapping) else {})
        if not operations:
            continue
        sort_target = operations.get(Operation.SORT)
        bindings.append(
            FieldBinding(
                field_id=str(entry["field_id"]),
                projection=projection,
                projection_revision=revision,
                mapping_type=str(spec.get("type") or "keyword"),
                operation_fields=operations,
                # The indexer writes the whole namespace object, so the value is already
                # at this path.
                source_path=path,
                # The field's name within its two-segment namespace.
                logical_name=path_key.split(".", 2)[-1],
                sort_mapping_type=(
                    "keyword" if sort_target and sort_target.endswith(".keyword") else None
                ),
            )
        )
    return bindings


def same_binding(left: FieldBinding, right: FieldBinding) -> bool:
    """Whether two bindings resolve every operation alike, whatever revision recorded them."""
    return (
        left.operation_fields == right.operation_fields
        and left.mapping_type == right.mapping_type
        and left.source_path == right.source_path
        and left.sort_mapping_type == right.sort_mapping_type
        and left.normalizer == right.normalizer
    )
