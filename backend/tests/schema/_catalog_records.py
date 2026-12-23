"""Catalog records for tests: build and compile a seeded block by namespace without a table.

:func:`compile_catalog_block` builds the records the seeder would write from the catalog and
delegates to ``block_compiler.compile_block_major``, the one compiler. Only tests need this: at
runtime the artifact route reads the stored records.
"""

from __future__ import annotations

from typing import Any

from domain.block_compiler import compile_block_major
from domain.catalog import CatalogBlock, CatalogField, block_by_namespace
from domain.origin_fence import assert_block_fields_respect_origin
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Presentation,
)
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

__all__ = [
    "block_records_for",
    "compile_catalog_block",
]


def _to_block(catalog_block: CatalogBlock) -> Block:
    return Block(
        block_id=catalog_block.block_id,
        namespace=catalog_block.namespace,
        plane=Plane(catalog_block.plane),
        scope=Scope(catalog_block.scope),
        origin=Origin.SYSTEM,
        status=BlockStatus.ACTIVE,
        latest_major=catalog_block.major,
        display_name=catalog_block.namespace,
        # Carried because the editability floor READS IT: `path_resolver._capability_with_floor`
        # forces `editable=False` for a `technical`/`structural` group on a representation-scope
        # block. Dropping it here would leave every embedded EXIF/ID3 tag client-writable, which
        # is how a file's own metadata and the platform's copy drift apart with nothing
        # recording which is authoritative.
        presentation=Presentation(group=catalog_block.presentation_group),
    )


def _to_field(catalog_field: CatalogField) -> Field:
    """One canonical field as its stored record.

    ``immutable=True`` because every field here is referenced by a published major, which
    is exactly the condition the freeze keys on. Setting it truthfully at construction
    means the snapshot cannot be mistaken for editable draft state.
    """
    return Field(
        field_id=catalog_field.field_id,
        type=catalog_field.field_type,
        origin=Origin.SYSTEM,
        display_name=catalog_field.display_name,
        # The seeder stores it, so an offline compile must too (it reaches the artifact
        # route's described `fields`).
        description=catalog_field.description,
        unit=catalog_field.unit,
        # The same bag the seeder stores, so an offline compile matches a live one.
        constraints=dict(catalog_field.constraints),
        immutable=True,
        capability_floor=Capability(
            editable=catalog_field.editable,
            searchable=catalog_field.searchable,
            filterable=catalog_field.filterable,
            sortable=catalog_field.sortable,
            match_strategies=list(catalog_field.match),
        ),
    )


def _to_block_version(catalog_block: CatalogBlock, block: Block) -> BlockVersion:
    """The published major, with the origin fence applied to its resolved snapshot.

    The fence runs HERE rather than only at the API, because this is the point where
    references become resolved ``Field`` records, the only point at which the origin
    question is answerable.
    """
    fields = [_to_field(f) for f in catalog_block.fields]
    assert_block_fields_respect_origin(block, fields)
    return BlockVersion(
        block_id=catalog_block.block_id,
        major=catalog_block.major,
        status=VersionStatus.ACTIVE,
        fields=[
            BlockFieldReference(
                field_id=f.field_id,
                name=f.name,
                required=f.name in catalog_block.required,
                source_tag=ref.source_tag,
            )
            for f, ref in zip(catalog_block.fields, catalog_block.field_refs, strict=True)
        ],
        field_snapshot=fields,
        granularity_policy=catalog_block.granularity_policy,
        relationship=catalog_block.relationship,
        key_policy=list(catalog_block.key_policy),
        open=catalog_block.open,
    )


def block_records_for(namespace: str) -> tuple[Block, BlockVersion]:
    """The block and published version a catalog namespace seeds."""
    catalog_block = block_by_namespace(namespace)
    block = _to_block(catalog_block)
    return block, _to_block_version(catalog_block, block)


def compile_catalog_block(namespace: str) -> dict[str, Any]:
    """Compile the artifact of one seeded block, by namespace."""
    block, version = block_records_for(namespace)
    return compile_block_major(block, version)
