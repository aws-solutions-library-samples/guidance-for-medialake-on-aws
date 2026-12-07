"""Catalog records for tests: compile seeded profiles by name without a table.

:func:`compile_catalog_composition` takes profile **names**, builds the records the seeder
would write from the catalog, and delegates to ``block_compiler.compile_composition``, the
one compiler. Only tests need this: at runtime the compile route reads the stored records.
"""

from __future__ import annotations

from typing import Any

from domain.block_compiler import compile_composition
from domain.catalog import CatalogBlock, CatalogField, block_by_id, profile_by_name
from domain.mount_table import compilation_cache_key, effective_mount_table
from domain.origin_fence import assert_block_fields_respect_origin
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Mount,
    Presentation,
    SchemaProfile,
)
from domain.vocabulary import (
    Assignment,
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    Scope,
    VersionStatus,
)

__all__ = [
    "compile_catalog_composition",
    "composition_records_for",
]


# ---------------------------------------------------------------------------
# V2 — the catalog-driven entry point
# ---------------------------------------------------------------------------
# The composition machinery came first, with each piece tested directly against
# hand-built records. What was missing was the entry point a caller actually uses:
# "compile the schema for an audio asset", which means resolving the NAME "audio" to a
# stored profile, its mounts to blocks, and those blocks to fields.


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
        extension_slot=catalog_block.extension_slot,
        # Carried because the editability floor READS IT: `path_resolver._capability_with_floor` forces
        # `editable=False` for a `technical`/`structural` group on a representation-scope block.
        # Dropping it here would leave every embedded EXIF/ID3 tag client-writable, which is how
        # a file's own metadata and the platform's copy drift apart with nothing recording which
        # is authoritative.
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

    The fence runs HERE rather than only at the API, and the reason is that this is the
    point where references become resolved ``Field`` records — the only point at which the
    origin question is answerable. A check on the reference list could not answer it: a
    ``BlockFieldReference`` carries an id and a name and nothing else.

    Every catalog field is ``origin=system`` so this cannot fire for the seeded catalog
    today. That is exactly why it is wired in rather than left for the first tenant-authored
    system block: an unreachable check added later is a check nobody has ever seen pass.
    """
    fields = [_to_field(f) for f in catalog_block.fields]
    assert_block_fields_respect_origin(block, fields)
    return BlockVersion(
        block_id=catalog_block.block_id,
        major=catalog_block.major,
        status=VersionStatus.ACTIVE,
        fields=[
            # A **bare** field id with no `@major`. The reference carries the
            # mount-site name because that is what the path is built from, and the id
            # because that is the stable handle.
            BlockFieldReference(field_id=f.field_id, name=f.name)
            for f in catalog_block.fields
        ],
        # The snapshot a published major pins, and what `contentHash` covers. Without it,
        # editing a field silently changes an already-published major and pin-major is
        # not a versioning scheme.
        field_snapshot=fields,
        granularity_policy=catalog_block.granularity_policy,
    )


def composition_records_for(
    profile_names: list[str],
) -> tuple[list[SchemaProfile], dict[str, Block], dict[str, BlockVersion]]:
    """Resolve profile names to the records `compile_composition` needs.

    Returned rather than compiled so a caller can inspect the resolution — the step that
    used to be missing is also the step most likely to be wrong, and a function that only
    returns an artifact gives nothing to assert against when it is.
    """
    profiles: list[SchemaProfile] = []
    blocks: dict[str, Block] = {}
    versions: dict[str, BlockVersion] = {}

    for name in profile_names:
        catalog_profile = profile_by_name(name)
        mounts: list[Mount] = []
        for catalog_mount in catalog_profile.mounts:
            catalog_block = block_by_id(catalog_mount.block_id)
            block = _to_block(catalog_block)
            blocks[catalog_block.block_id] = block
            versions[f"{catalog_block.block_id}@{catalog_block.major}"] = _to_block_version(
                catalog_block, block
            )
            mounts.append(
                Mount(
                    # Deterministic mount id: the same profile compiled twice must produce
                    # the same table, and a minted id would make the cache key differ per
                    # call while the composition is identical.
                    mount_id=(
                        f"mnt-{catalog_profile.name}-{catalog_block.namespace}"
                        f"-{catalog_mount.path or 'root'}"
                    ),
                    block_id=catalog_block.block_id,
                    major=catalog_block.major,
                    kind=MountKind.PATH,
                    path=catalog_mount.path,
                    cardinality=Cardinality(catalog_mount.cardinality),
                    purposes=list(catalog_mount.purposes),
                )
            )
        profiles.append(
            SchemaProfile(
                profile_id=catalog_profile.profile_id,
                display_name=catalog_profile.name,
                scope=Scope.ASSET,
                origin=Origin.SYSTEM,
                assignment=Assignment.DERIVED,
                axis_id=catalog_profile.axis,
                axis_value=catalog_profile.axis_value,
                mounts=mounts,
            )
        )
    return profiles, blocks, versions


def compile_catalog_composition(
    *, profile_ids: list[str], tenant_id: str = "SYSTEM"
) -> dict[str, Any]:
    """Compile the artifact for a set of profile **names**.

    ``profile_ids`` is named for the caller's vocabulary — callers pass
    ``["audio"]`` — and resolves through the axis value, which is what a classifier
    produces. Resolving by name is the step the composition machinery could not do: it needs
    stored profile and axis records, so it waited on the axes and the catalog.

    ``tenant_id`` defaults to ``SYSTEM`` because the seeded catalog is the platform's, and
    it is in the cache key because the same profile set in two tenants can resolve to
    different blocks — the pre-fix key omitted it, so one tenant could serve
    another's artifact.

    The result is order-independent: ``["news", "episodic"]`` and
    ``["episodic", "news"]`` compile to the same artifact, because every combining step
    in `effective_mount_table` is a meet.
    """
    profiles, blocks, versions = composition_records_for(profile_ids)
    table = effective_mount_table(profiles)
    key, cache_key_inputs = compilation_cache_key(
        tenant_id=tenant_id,
        table=table,
        block_content_hashes={
            token: version.content_hash or token for token, version in versions.items()
        },
    )
    return compile_composition(
        table,
        blocks=blocks,
        versions=versions,
        composition_id=key,
        cache_key_inputs=cache_key_inputs,
    )
