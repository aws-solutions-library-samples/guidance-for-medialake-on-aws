"""``GET /schemas/blocks/{blockId}/index-state``: flagged paths and the field budget.

The paths are the ones the content-index mapping carries (the same ``mapping_item`` the
mappings route and the publish budget use), and the budget counts the block's own partition
the way the publish check does.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.field_budget import budget_for
from domain.records import (
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    IndexFlags,
)
from domain.vocabulary import Origin, Plane, Scope, VersionStatus

from shared_utilities.content_mapping import Family
from tests.schema.api.test_blocks_routes import _event, _resolve

TENANT = "t-acme"


def _block(block_id: str, namespace: str, *, scope=Scope.ASSET, origin=Origin.TENANT) -> Block:
    return Block(
        block_id=block_id,
        namespace=namespace,
        plane=Plane.ASSET,
        scope=scope,
        origin=origin,
        owner_tenant_id=TENANT if origin is Origin.TENANT else None,
        publish_seq=3,
    )


def _field(field_id: str, field_type: str = "string", **floor: bool) -> Field:
    return Field(
        field_id=field_id,
        type=field_type,
        owner_tenant_id=TENANT,
        capability_floor=Capability(
            **{"searchable": False, "filterable": False, "sortable": False, **floor}
        ),
    )


def _version(block: Block, refs: list[tuple[str, Field]]) -> BlockVersion:
    return BlockVersion(
        block_id=block.block_id,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id=f.field_id, name=name) for name, f in refs],
        field_snapshot=[f for _, f in refs],
        content_hash=f"h-{block.block_id}",
        published_at="2026-12-01T00:00:00Z",
    )


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = TENANT
    ctx.user_id = "u-1"
    with patch("api.routes.index_state.get_current_context", return_value=ctx):
        yield ctx


def _get(block: Block | None, blocks: list[Block], versions: dict, configs: dict):
    with (
        patch("api.routes.index_state._repository.get_block", return_value=block),
        patch("api.routes.index_state._repository.list_blocks", return_value=blocks),
        patch(
            "api.routes.index_state._repository.list_block_versions",
            side_effect=lambda _t, block_id: versions.get(block_id, []),
        ),
        patch("api.routes.index_state._repository.list_block_configs", return_value=configs),
    ):
        block_id = block.block_id if block else "blk-missing"
        return _resolve(_event("GET", f"/schemas/blocks/{block_id}/index-state"))


def test_flagged_paths_follow_the_floor_and_the_settings(context) -> None:
    rights = _block("blk-rights", "custom.rights")
    title = _field("f-title", searchable=True)
    region = _field("f-region")
    stored = _field("f-note")
    versions = {
        "blk-rights": [_version(rights, [("title", title), ("region", region), ("note", stored)])]
    }
    configs = {"blk-rights": BlockConfig(indexing={"region": IndexFlags(filterable=True)})}

    status, body, _ = _get(rights, [rights], versions, configs)

    assert status == 200
    data = body["data"]
    assert data["kind"] == "asset"
    assert data["family"] == "assets"
    assert data["revision"] == 3
    assert data["flaggedPaths"] == {
        "custom.rights.region": {
            "fieldId": "f-region",
            "type": "string",
            "searchable": False,
            "filterable": True,
            "sortable": False,
        },
        "custom.rights.title": {
            "fieldId": "f-title",
            "type": "string",
            "searchable": True,
            "filterable": False,
            "sortable": False,
        },
    }
    # A named field with no flag is stored only and has no path.
    assert "custom.rights.note" not in data["flaggedPaths"]
    assert data["introducedAt"] == {
        "region": "2026-12-01T00:00:00Z",
        "title": "2026-12-01T00:00:00Z",
    }


def test_the_budget_counts_the_tenant_partition_in_the_block_family(context) -> None:
    rights = _block("blk-rights", "custom.rights")
    other = _block("blk-other", "custom.other")
    seeded = _block("blk-sys", "technical.video", origin=Origin.SYSTEM)
    person = _block("blk-person", "entity.person", scope=Scope.ENTITY)
    flagged = _field("f-a", searchable=True)
    versions = {
        block.block_id: [_version(block, [("a", flagged)])]
        for block in (rights, other, seeded, person)
    }

    _, solo, _ = _get(rights, [rights], versions, {})
    _, body, _ = _get(rights, [rights, other, seeded, person], versions, {})

    budget = body["data"]["budget"]
    assert budget["family"] == "assets"
    assert budget["limit"] == budget_for(Family.ASSETS, system=False)
    # Another tenant asset block counts; a system block and an entity block do not.
    assert budget["used"] > solo["data"]["budget"]["used"]
    _, with_other_only, _ = _get(rights, [rights, other], versions, {})
    assert budget["used"] == with_other_only["data"]["budget"]["used"]


def test_a_block_with_no_content_document_has_no_family_paths_or_budget(context) -> None:
    link = _block("blk-rel", "relationship.part-of", scope=Scope.RELATIONSHIP)
    status, body, _ = _get(link, [link], {}, {})
    assert status == 200
    assert body["data"]["family"] is None
    assert body["data"]["flaggedPaths"] == {}
    assert body["data"]["budget"] is None


def test_an_unpublished_block_has_no_paths_and_still_reports_its_budget(context) -> None:
    fresh = _block("blk-new", "custom.new")
    _, body, _ = _get(fresh, [fresh], {}, {})
    assert body["data"]["flaggedPaths"] == {}
    assert body["data"]["budget"]["used"] == 0


def test_an_unknown_block_is_404(context) -> None:
    status, body, _ = _get(None, [], {}, {})
    assert status == 404
    assert body["error"]["code"] == "SCHEMA-001"
