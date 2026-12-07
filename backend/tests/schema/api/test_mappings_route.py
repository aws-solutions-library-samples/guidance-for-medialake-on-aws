"""``GET /schemas/mappings``: the content-index mapping the indexes reconciler applies.

The mapping is the one the publish route generates, merged over every non-draft major with
the earliest definition of a path kept, because a content index only grows.
"""

from __future__ import annotations

from domain.identifiers import BLOCK_PREFIX, FIELD_PREFIX, mint_id
from domain.records import Block, BlockFieldReference, BlockVersion, Capability, Field
from domain.vocabulary import Plane, Scope, VersionStatus
from routes.mappings import document_kind, mapping_item

TENANT = "t-map"


def _block(namespace: str, *, scope: Scope = Scope.ASSET, plane: Plane = Plane.ASSET) -> Block:
    return Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace=namespace,
        plane=plane,
        scope=scope,
        owner_tenant_id=TENANT,
    )


def _field(field_type: str = "string", **floor: bool) -> Field:
    return Field(
        field_id=mint_id(FIELD_PREFIX),
        type=field_type,
        owner_tenant_id=TENANT,
        capability_floor=Capability(**floor),
    )


def _version(block, major, refs, *, status=VersionStatus.ACTIVE, at="2026-12-01T00:00:00Z"):
    return BlockVersion(
        block_id=block.block_id,
        major=major,
        status=status,
        fields=[BlockFieldReference(field_id=f.field_id, name=name) for name, f in refs],
        field_snapshot=[] if status is VersionStatus.DRAFT else [f for _, f in refs],
        content_hash=f"h-{block.block_id}-{major}",
        published_at=None if status is VersionStatus.DRAFT else at,
    )


def test_scope_and_plane_decide_the_document_kind() -> None:
    assert document_kind(_block("custom.rights")) == "asset"
    assert document_kind(_block("custom.shots", plane=Plane.SEGMENT)) == "segment"
    assert document_kind(_block("entity.person", scope=Scope.ENTITY)) == "entity"
    assert document_kind(_block("embedded.exif", scope=Scope.REPRESENTATION)) is None
    assert document_kind(_block("relationship.part-of", scope=Scope.RELATIONSHIP)) is None


def test_majors_merge_earliest_first_and_drafts_are_ignored() -> None:
    block = _block("custom.rights")
    licensor = _field(filterable=True)
    region = _field()
    first = _version(block, 1, [("licensor", licensor)], at="2026-12-01T00:00:00Z")
    second = _version(
        block, 2, [("licensor", licensor), ("region", region)], at="2026-12-02T00:00:00Z"
    )
    draft = _version(block, 3, [("draftOnly", _field())], status=VersionStatus.DRAFT)

    item = mapping_item(block, "asset", [second, draft, first])

    assert item is not None
    assert item["revision"] == 2
    assert set(item["mapping"]["properties"]) == {"licensor", "region", "ext"}
    assert item["introducedAt"] == {
        "licensor": "2026-12-01T00:00:00Z",
        "region": "2026-12-02T00:00:00Z",
    }
    assert item["flaggedPaths"]["custom.rights.licensor"]["filterable"] is True
    # Search binds by the catalog field id, so the path carries it.
    assert item["flaggedPaths"]["custom.rights.licensor"]["field_id"] == licensor.field_id
    assert "custom.rights.draftOnly" not in item["flaggedPaths"]


def test_a_block_with_only_drafts_has_no_mapping() -> None:
    block = _block("custom.rights")
    draft = _version(block, 1, [("licensor", _field())], status=VersionStatus.DRAFT)
    assert mapping_item(block, "asset", [draft]) is None


def test_the_mapping_is_the_one_publish_generates() -> None:
    from domain.mapping_generator import mapping_for_block_major

    block = _block("custom.rights").model_copy(update={"extension_slot": None})
    field = _field("text", searchable=True)
    version = _version(block, 1, [("summary", field)])
    expected, _, _ = mapping_for_block_major(
        namespace_extension_slot=None, references=version.fields, resolved_fields=[field]
    )
    assert mapping_item(block, "asset", [version])["mapping"] == expected
