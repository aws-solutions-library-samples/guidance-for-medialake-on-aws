"""Representation is a block scope: which profiles may mount it, where it compiles, and the
publish rule that keeps a path's type stable across majors.

Covers SCHEMA-070 (a profile mounting a block of a scope it may not compose), the
``properties.representations`` section of a compiled artifact, and SCHEMA-065 (a major
re-typing a path an earlier major published).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.block_compiler import REPRESENTATION_ID_PATTERN, compile_composition
from domain.conflicts import assert_scope_compatible
from domain.errors import PathTypeChangedError, ScopeIncompatibleMountError
from domain.identifiers import BLOCK_PREFIX, FIELD_PREFIX, MOUNT_PREFIX, PROFILE_PREFIX, mint_id
from domain.mount_table import effective_mount_table
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Field,
    Mount,
    SchemaProfile,
)
from domain.vocabulary import Cardinality, Plane, Scope, VersionStatus

TENANT = "t-rep"


def _block(namespace: str, scope: Scope = Scope.ASSET) -> Block:
    return Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace=namespace,
        plane=Plane.ASSET,
        scope=scope,
        owner_tenant_id=TENANT,
    )


def _field(field_type: str = "string", **kwargs) -> Field:
    return Field(field_id=mint_id(FIELD_PREFIX), type=field_type, owner_tenant_id=TENANT, **kwargs)


def _version(block: Block, major: int, name: str, field: Field, status=VersionStatus.ACTIVE):
    return BlockVersion(
        block_id=block.block_id,
        major=major,
        status=status,
        fields=[BlockFieldReference(field_id=field.field_id, name=name)],
        field_snapshot=[field],
        content_hash=f"h-{block.block_id}-{major}",
    )


def _mount(block: Block, path: str, **kwargs) -> Mount:
    return Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path=path,
        cardinality=Cardinality.ONE,
        **kwargs,
    )


def _profile(scope: Scope, mounts: list[Mount] | None = None) -> SchemaProfile:
    return SchemaProfile(
        profile_id=mint_id(PROFILE_PREFIX),
        owner_tenant_id=TENANT,
        scope=scope,
        mounts=mounts or [],
    )


# --------------------------------------------------------------------------- #
# SCHEMA-070 — scope compatibility
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("block_scope", [Scope.ASSET, Scope.REPRESENTATION])
def test_an_asset_profile_mounts_asset_and_representation_blocks(block_scope) -> None:
    assert_scope_compatible(_profile(Scope.ASSET), _block("acme.x", block_scope))


@pytest.mark.parametrize(
    ("profile_scope", "block_scope"),
    [
        (Scope.ENTITY, Scope.REPRESENTATION),
        (Scope.ENTITY, Scope.ASSET),
        (Scope.COLLECTION, Scope.ENTITY),
        (Scope.RELATIONSHIP, Scope.ASSET),
        (Scope.ASSET, Scope.ENTITY),
    ],
)
def test_any_other_pairing_is_schema_070(profile_scope, block_scope) -> None:
    with pytest.raises(ScopeIncompatibleMountError) as exc:
        assert_scope_compatible(_profile(profile_scope), _block("acme.x", block_scope))
    assert exc.value.error_code == "SCHEMA-070"
    assert exc.value.status_code == 422


# --------------------------------------------------------------------------- #
# The representations section of a compiled artifact
# --------------------------------------------------------------------------- #


def _compile(*mounted: tuple[Block, str, list[str]]) -> dict:
    versions: dict[str, BlockVersion] = {}
    mounts: list[Mount] = []
    for block, path, purposes in mounted:
        versions[f"{block.block_id}@1"] = _version(block, 1, "value", _field())
        mounts.append(_mount(block, path, purposes=purposes))
    table = effective_mount_table([_profile(Scope.ASSET, mounts)])
    return compile_composition(
        table,
        blocks={block.block_id: block for block, _, _ in mounted},
        versions=versions,
        composition_id="cmp-rep",
    )


def test_a_representation_block_compiles_under_each_rendition_not_the_asset_root() -> None:
    asset = _block("technical.video")
    exif = _block("embedded.exif", Scope.REPRESENTATION)
    artifact = _compile((asset, "technical.video", []), (exif, "embedded.exif", ["still"]))

    properties = artifact["properties"]
    assert "technical" in properties
    assert "embedded" not in properties
    rendition = properties["representations"]["patternProperties"][REPRESENTATION_ID_PATTERN]
    site = rendition["properties"]["metadata"]["properties"]["embedded.exif"]
    assert site["x-purposes"] == ["still"]
    assert site["$ref"].startswith("#/$defs/")


def test_a_mount_for_every_rendition_records_no_purposes() -> None:
    exif = _block("embedded.exif", Scope.REPRESENTATION)
    artifact = _compile((exif, "embedded.exif", []))
    rendition = artifact["properties"]["representations"]["patternProperties"][
        REPRESENTATION_ID_PATTERN
    ]
    assert "x-purposes" not in rendition["properties"]["metadata"]["properties"]["embedded.exif"]


def test_no_representations_section_without_a_representation_block() -> None:
    artifact = _compile((_block("technical.video"), "technical.video", []))
    assert "representations" not in artifact.get("properties", {})


# --------------------------------------------------------------------------- #
# SCHEMA-065 — a published path keeps its type
# --------------------------------------------------------------------------- #


def _assert_stable(block: Block, major: int, name: str, field: Field, earlier: list[BlockVersion]):
    """Run the publish check for one incoming ``name -> field`` against ``earlier`` majors."""
    from api.routes import block_versions

    with patch.object(block_versions._repository, "list_block_versions", return_value=earlier):
        block_versions._assert_path_types_stable(
            TENANT, block, major, [BlockFieldReference(field_id=field.field_id, name=name)], [field]
        )


def test_a_major_that_retypes_a_published_path_is_schema_065() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("string"))
    with pytest.raises(PathTypeChangedError) as exc:
        _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])
    assert exc.value.error_code == "SCHEMA-065"
    assert "bitrate" in str(exc.value)


def test_an_archived_major_still_pins_the_type() -> None:
    """Its documents are still in the index under the old type."""
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("string"), VersionStatus.ARCHIVED)
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])


def test_an_array_item_type_change_is_a_type_change() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "tags", _field("array", constraints={"items": {"type": "string"}}))
    incoming = _field("array", constraints={"items": {"type": "integer"}})
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 2, "tags", incoming, [earlier])


@pytest.mark.parametrize(
    ("earlier_items", "incoming_items"),
    [
        ("timecode", "timecode"),
        ("timecode", {"type": "timecode"}),
        ({"type": "timecode"}, "timecode"),
        ({"type": "timecode"}, {"type": "timecode"}),
    ],
)
def test_an_item_type_given_as_a_name_or_a_schema_publishes(earlier_items, incoming_items) -> None:
    """The catalog stores ``items`` as a type name; an author may write a schema. Same type."""
    block = _block("acme.tech")
    earlier = _version(block, 1, "occursAt", _field("array", constraints={"items": earlier_items}))
    _assert_stable(
        block, 2, "occursAt", _field("array", constraints={"items": incoming_items}), [earlier]
    )


def test_an_item_type_name_change_is_a_type_change() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "tags", _field("array", constraints={"items": "string"}))
    with pytest.raises(PathTypeChangedError):
        _assert_stable(
            block, 2, "tags", _field("array", constraints={"items": {"type": "number"}}), [earlier]
        )


def test_both_item_spellings_have_one_path_signature() -> None:
    from api.routes.block_versions import _path_signature

    named = _path_signature(_field("array", constraints={"items": "timecode"}))
    schema = _path_signature(_field("array", constraints={"items": {"type": "timecode"}}))
    assert named == schema == "array<timecode>"
    assert _path_signature(_field("array")) == "array<?>"


def test_the_major_being_published_is_not_compared_with_itself() -> None:
    block = _block("acme.tech")
    itself = _version(block, 2, "bitrate", _field("string"))
    _assert_stable(block, 2, "bitrate", _field("integer"), [itself])


def test_the_same_type_or_a_new_path_publishes() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("integer"))
    _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])
    _assert_stable(block, 2, "bitrate_text", _field("string"), [earlier])
