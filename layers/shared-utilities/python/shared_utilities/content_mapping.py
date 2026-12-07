"""The content-index mapping vocabulary the reconciler and its callers share.

Schema derives each published block major's ``metadata.{namespace}`` sub-mapping at publish
time (``backend/src/schema/domain/mapping_generator.py``), because the derivation needs the
field records and their capability floors, which only Schema has. The indexes service applies
that mapping to the tenant's content index. This module is the small, schema-agnostic half
both sides need: the index families, the kind-to-family table, the mapping path, the
OpenSearch total-fields counter, and :class:`Derivation`, the per-namespace unit the
reconcile loop (:mod:`shared_utilities.tenant_index`) applies.

Pure: no I/O and no AWS imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

__all__ = [
    "FAMILY_BY_KIND",
    "METADATA",
    "Derivation",
    "DerivedPath",
    "Family",
    "count_mapped_fields",
    "derivation_from_mapping",
    "mapping_path",
    "merge_namespace_mappings",
]


class Family(StrEnum):
    """The per-tenant index families. One physical index per (family, tenant)."""

    ASSETS = "assets"
    ENTITIES = "entities"
    VECTORS = "vectors"


#: The family each mapped document kind is indexed in. ``relationship`` documents live in
#: the entities index but carry no block metadata, so no block maps into them.
FAMILY_BY_KIND: Mapping[str, Family] = MappingProxyType(
    {
        "asset": Family.ASSETS,
        "segment": Family.ASSETS,
        "entity": Family.ENTITIES,
    }
)

#: The root object every block path is mapped under. It belongs to the owner's baseline.
METADATA = "metadata"


@dataclass(frozen=True)
class DerivedPath:
    """One mapped path of a namespace.

    Attributes:
        path: The path relative to the namespace object (``licensor``, ``rights.region``).
        field: Its full mapping path ``metadata.{ns}.{path}``.
        mapping: The leaf mapping as Schema generated it.
    """

    path: str
    field: str
    mapping: Mapping[str, Any]


@dataclass(frozen=True)
class Derivation:
    """The mapping one namespace contributes to one family's index.

    Attributes:
        namespace: The block namespace (dotted, such as ``embedded.exif``).
        kind: The document kind its fields are written on (``asset``, ``segment``, ``entity``).
        family: The family it is indexed in.
        mapping: The ``PUT _mapping`` body, rooted at ``metadata`` (``{}`` when nothing maps).
        paths: Every mapped leaf path, keyed by its relative path.
        field_count: The total-fields count the namespace adds below ``metadata``, counting
            the namespace's own object parents.
    """

    namespace: str
    kind: str
    family: Family | None
    mapping: Mapping[str, Any]
    paths: Mapping[str, DerivedPath]
    field_count: int


def mapping_path(namespace: str, path: str) -> str:
    """``metadata.{ns}.{path}``: where a block path is indexed."""
    return f"{METADATA}.{namespace}.{path}"


def count_mapped_fields(properties: Mapping[str, Any]) -> int:
    """OpenSearch's total-fields count of a ``properties`` block.

    Every leaf, every multi-field and every object parent counts one, which is how
    OpenSearch charges ``index.mapping.total_fields.limit``.
    """
    return sum(
        1 + len(value.get("fields", {})) + count_mapped_fields(value.get("properties", {}))
        for value in properties.values()
    )


def merge_namespace_mappings(mappings: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Union several majors' ``metadata.{ns}`` sub-mappings, earliest first.

    A content index only grows, so a path an earlier major mapped stays mapped as it was:
    the first definition of a path wins and later majors only add paths. Schema refuses a
    major that re-types a published path (``SCHEMA-065``), so a later definition differs
    at most in analysis, which OpenSearch could not apply to an existing field anyway.
    """
    merged: dict[str, Any] = {}
    for mapping in mappings:
        _merge_into(merged, mapping)
    return merged


def _merge_into(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    for key, value in source.items():
        if key != "properties":
            target.setdefault(key, deepcopy(value))
            continue
        properties = target.setdefault("properties", {})
        for name, child in value.items():
            if name not in properties:
                properties[name] = deepcopy(child)
            elif isinstance(child, Mapping) and "properties" in child:
                _merge_into(properties[name], child)


def derivation_from_mapping(
    namespace: str, kind: str, namespace_mapping: Mapping[str, Any]
) -> Derivation:
    """The :class:`Derivation` for one namespace's generated sub-mapping.

    Args:
        namespace: The dotted block namespace.
        kind: The document kind the block's fields are written on.
        namespace_mapping: The ``metadata.{namespace}`` object Schema generated
            (``{"type": "object", "dynamic": False, "properties": {...}}``).
    """
    family = FAMILY_BY_KIND.get(kind)
    properties = dict(namespace_mapping.get("properties") or {})
    if family is None or not properties:
        return Derivation(namespace, kind, family, {}, MappingProxyType({}), 0)

    paths: dict[str, DerivedPath] = {}
    _collect_leaves(namespace, "", properties, paths)

    # Every namespace segment is an explicit object parent under ``metadata``.
    segments = namespace.split(".")
    root: dict[str, Any] = {}
    cursor = root
    for segment in segments[:-1]:
        cursor = cursor.setdefault("properties", {}).setdefault(segment, {})
    cursor.setdefault("properties", {})[segments[-1]] = {
        key: deepcopy(value) for key, value in namespace_mapping.items()
    }
    mapping = {"properties": {METADATA: root}}
    field_count = (len(segments) - 1) + 1 + count_mapped_fields(properties)
    return Derivation(
        namespace,
        kind,
        family,
        mapping,
        MappingProxyType(dict(sorted(paths.items()))),
        field_count,
    )


def _collect_leaves(
    namespace: str, prefix: str, properties: Mapping[str, Any], out: dict[str, DerivedPath]
) -> None:
    for name, child in properties.items():
        path = f"{prefix}{name}"
        nested = child.get("properties") if isinstance(child, Mapping) else None
        if nested:
            _collect_leaves(namespace, f"{path}.", nested, out)
            continue
        out[path] = DerivedPath(path, mapping_path(namespace, path), MappingProxyType(dict(child)))
