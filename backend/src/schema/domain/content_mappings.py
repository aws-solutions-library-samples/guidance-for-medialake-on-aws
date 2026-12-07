"""One block's content-index mapping, as the indexes service applies it (design 7.3).

Shared by ``GET /v1/schemas/mappings`` (what the reconciler reads) and the publish route's
field budget check (``SCHEMA-067``), so the mapping a publish is charged for is the mapping
the index receives. Pure: no I/O.
"""

from __future__ import annotations

from typing import Any

from domain.mapping_generator import mapping_for_block_major
from domain.records import Block, BlockVersion
from domain.vocabulary import Plane, Scope, VersionStatus

from shared_utilities.content_mapping import merge_namespace_mappings

__all__ = ["DOCUMENT_KINDS", "document_kind", "mapping_item"]

#: The document kinds a block's fields are written on.
DOCUMENT_KINDS = ("asset", "segment", "entity")


def document_kind(block: Block) -> str | None:
    """The content document a block's fields are written on, or ``None`` when none is."""
    if block.scope is Scope.ENTITY:
        return "entity"
    if block.scope is Scope.ASSET:
        return "segment" if block.plane is Plane.SEGMENT else "asset"
    return None


def mapping_item(block: Block, kind: str, versions: list[BlockVersion]) -> dict[str, Any] | None:
    """The merged mapping, path history and capability flags of one block's published majors."""
    published = sorted(
        (version for version in versions if version.status is not VersionStatus.DRAFT),
        key=lambda version: version.major,
    )
    if not published:
        return None
    bodies: list[dict[str, Any]] = []
    introduced: dict[str, str] = {}
    flagged: dict[str, dict[str, Any]] = {}
    for version in published:
        body, _queryable, _field_ids = mapping_for_block_major(
            namespace_extension_slot=block.extension_slot,
            references=version.fields,
            resolved_fields=version.field_snapshot,
        )
        bodies.append(body)
        by_id = {field.field_id: field for field in version.field_snapshot}
        for reference in version.fields:
            if version.published_at:
                introduced.setdefault(reference.name, version.published_at)
            record = by_id.get(reference.field_id)
            if record is None:
                continue
            floor = record.capability_floor
            # The latest major's flags win: they decide search bindings, never the mapping.
            flagged[f"{block.namespace}.{reference.name}"] = {
                # The catalog field the path declares: search binds by it.
                "field_id": reference.field_id,
                "kind": kind,
                "type": record.type,
                "searchable": bool(floor.searchable),
                "filterable": bool(floor.filterable),
                "sortable": bool(floor.sortable),
            }
    return {
        "namespace": block.namespace,
        "blockId": block.block_id,
        "kind": kind,
        "revision": published[-1].major,
        "mapping": merge_namespace_mappings(bodies),
        "introducedAt": introduced,
        "flaggedPaths": flagged,
    }
