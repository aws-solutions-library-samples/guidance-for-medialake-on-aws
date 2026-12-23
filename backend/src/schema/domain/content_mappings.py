"""One block's content-index mapping, as the indexes service applies it (design 7.3).

Shared by ``GET /v1/schemas/mappings`` (what the reconciler reads) and the publish route's
field budget check (``SCHEMA-067``), so the mapping a publish is charged for is the mapping
the index receives. Pure: no I/O.
"""

from __future__ import annotations

from typing import Any

from domain.indexing import effective_flags
from domain.mapping_generator import LOOSE_BLOB_PATH, LOOSE_TEXT_PATH, mapping_for_block_major
from domain.records import Block, BlockConfig, BlockVersion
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
    if block.scope is Scope.REPRESENTATION and block.plane is Plane.ASSET:
        # A per-file block's named values are the asset's global values: the source file's are
        # indexed on the asset document under ``metadata.{namespace}.{field}``.
        return "asset"
    return None


def mapping_item(
    block: Block,
    kind: str,
    versions: list[BlockVersion],
    config: BlockConfig | None = None,
) -> dict[str, Any] | None:
    """The merged mapping, path history and capability flags of one block's published rows.

    ``config`` is the block's settings row: its ``indexing`` flags and ``loose_blob_index``
    switch decide which named fields get a typed path and whether an open row maps ``_loose``.
    Settings only turn on, so the union over every row only grows.

    The union runs over EVERY published row, superseded ones included, because an index only
    grows: a minor adds paths and a path an older row mapped stays mapped. ``revision`` is the
    block's ``publish_seq``, which rises on every publish, so the reconcile sees a minor.
    """
    config = config or BlockConfig()
    published = sorted(
        (version for version in versions if version.status is not VersionStatus.DRAFT),
        key=lambda version: (version.major, version.minor, version.patch),
    )
    if not published:
        return None
    bodies: list[dict[str, Any]] = []
    introduced: dict[str, str] = {}
    flagged: dict[str, dict[str, Any]] = {}
    for version in published:
        body, _queryable, _field_ids = mapping_for_block_major(
            references=version.fields,
            resolved_fields=version.field_snapshot,
            indexing=config.indexing,
            loose_blob_index=config.loose_blob_index,
            open=version.open,
        )
        bodies.append(body)
        # The loose entries are paths like any other: the reconcile scopes their backfill
        # from this time, and a path with no time is never backfilled.
        if version.published_at:
            for loose in (LOOSE_BLOB_PATH, LOOSE_TEXT_PATH):
                if loose in body.get("properties", {}):
                    introduced.setdefault(loose, version.published_at)
        by_id = {field.field_id: field for field in version.field_snapshot}
        for reference in version.fields:
            record = by_id.get(reference.field_id)
            if record is None:
                continue
            flags = effective_flags(record.capability_floor, config.indexing.get(reference.name))
            if not any(flags.values()):
                continue  # named, not flagged: stored only, no path
            if version.published_at:
                introduced.setdefault(reference.name, version.published_at)
            # The newest row's flags win: they decide search bindings, never the mapping.
            flagged[f"{block.namespace}.{reference.name}"] = {
                # The catalog field the path declares: search binds by it.
                "field_id": reference.field_id,
                "kind": kind,
                "type": record.type,
                **flags,
            }
    return {
        "namespace": block.namespace,
        "blockId": block.block_id,
        "kind": kind,
        "revision": block.publish_seq,
        "mapping": merge_namespace_mappings(bodies),
        "introducedAt": introduced,
        "flaggedPaths": flagged,
    }
