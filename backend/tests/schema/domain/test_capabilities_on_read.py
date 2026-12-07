"""`GET /schemas/capabilities` is built from block records on every read.

The stored per-tenant projection, its rebuild worker, the S3 spill and the system-catalog
staleness stamp are gone. What replaced them must answer the questions they answered, from
the blocks directly:

* a tenant's own `scope=entity` block is a resolvable type (a template-imported type was
  missing from the stored projection, which only enumerated legacy schema records);
* an archived type drops, a deprecated one is flagged;
* the asset family carries the asset fields the tenant's asset profiles compose — not the
  segment lanes, and not the representation-only embedded facets;
* there is no representation family until a representation-scope block exists;
* the route serves what it built, with the document's own hash as its ETag.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from domain.capabilities import build_capabilities_document, compute_document_hash
from domain.catalog import (
    PROFILES,
    SYSTEM_BLOCKS,
    block_by_id,
    block_by_namespace,
    field_by_id,
    field_by_name,
)
from domain.records import Block, BlockFieldReference, BlockVersion, Presentation
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.block_capabilities import BlockCapabilitiesPort
from infra.constants import SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository
from workers.seed_catalog.handler import seed

from tests.schema.workers.test_seed_catalog import _FakeDynamo, _FakeTable

_TENANT = "t-acme"
_SCHEMA_SRC = Path(__file__).resolve().parents[3] / "src" / "schema"


@pytest.fixture
def repository() -> RecordRepository:
    repo = RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(_FakeTable()))
    with patch("workers.seed_catalog.handler.record_event"):
        seed(repo)
    return repo


def _tenant_entity_block(
    repo: RecordRepository, *, status: BlockStatus = BlockStatus.ACTIVE
) -> Block:
    """An imported `entity.episode` type: a tenant block reusing two system fields."""
    name_field = repo.get_field(SYSTEM_TENANT_ID, field_by_name("name").field_id)
    slug_field = repo.get_field(SYSTEM_TENANT_ID, field_by_name("slug").field_id)
    block = Block(
        block_id="blk-00000000-0000-4000-8000-00000000e9e9",
        namespace="entity.episode",
        plane=Plane.ASSET,
        scope=Scope.ENTITY,
        origin=Origin.TENANT,
        owner_tenant_id=_TENANT,
        status=status,
        display_name="Episode",
        presentation=Presentation(plural_display_name="Episodes", title_field="name"),
        latest_major=1,
    )
    repo.put_block(_TENANT, block)
    repo.put_block_version(
        _TENANT,
        BlockVersion(
            block_id=block.block_id,
            major=1,
            status=VersionStatus.ACTIVE,
            fields=[
                BlockFieldReference(field_id=name_field.field_id, name="name"),
                BlockFieldReference(field_id=slug_field.field_id, name="slug"),
            ],
            field_snapshot=[name_field, slug_field],
            key_policy=["slug"],
        ),
    )
    return block


def _document(repo: RecordRepository, tenant: str = _TENANT) -> dict[str, Any]:
    return build_capabilities_document(tenant, BlockCapabilitiesPort(repo))


class TestEntityTypesComeFromEntityBlocks:
    def test_a_tenant_entity_block_is_a_resolvable_type(self, repository):
        _tenant_entity_block(repository)
        episode = _document(repository)["resolvableTypes"]["episode"]
        assert episode["kind"] == "entityType"
        assert episode["displayName"] == "Episode"
        assert episode["pluralDisplayName"] == "Episodes"
        assert episode["defaultKeyPolicy"] == ["slug"]
        assert set(episode["keys"]) == {"id", "name", "slug"}
        assert episode["resolver"]["endpointTemplate"] == "entities?type=episode&q={value}"

    def test_another_tenant_does_not_see_it(self, repository):
        _tenant_entity_block(repository)
        assert "episode" not in _document(repository, "t-other")["resolvableTypes"]

    def test_an_archived_type_drops(self, repository):
        _tenant_entity_block(repository, status=BlockStatus.ARCHIVED)
        assert "episode" not in _document(repository)["resolvableTypes"]

    def test_a_deprecated_type_is_flagged(self, repository):
        _tenant_entity_block(repository, status=BlockStatus.DEPRECATED)
        assert _document(repository)["resolvableTypes"]["episode"]["deprecated"] is True

    def test_relationship_blocks_are_not_types(self, repository):
        types = _document(repository)["resolvableTypes"]
        assert not {"part-of", "portrays", "same-as", "based-in"} & set(types)

    def test_no_value_leaks(self, repository):
        """The closed identity vocabulary is a value list; the document is structural."""
        rendered = json.dumps(_document(repository))
        assert "human_person" not in rendered


class TestTheAssetFamilyIsComposed:
    def test_it_carries_mounted_asset_fields(self, repository):
        keys = _document(repository)["resolvableTypes"]["asset"]["keys"]
        for name in ("title", "description", "tags", "duration", "width", "codec"):
            assert name in keys, name
        assert keys["title"]["editable"] is True

    def test_it_carries_no_segment_lane_field(self, repository):
        keys = _document(repository)["resolvableTypes"]["asset"]["keys"]
        lane = block_by_namespace("video.shots")
        lane_only = {repository.get_field(SYSTEM_TENANT_ID, fid).field_id for fid in lane.field_ids}
        asset_names = {
            ref.name
            for ns in ("descriptive.base", "technical.general")
            for ref in repository.get_block_version(
                SYSTEM_TENANT_ID, block_by_namespace(ns).block_id, 1
            ).fields
        }
        lane_names = {
            ref.name
            for ref in repository.get_block_version(SYSTEM_TENANT_ID, lane.block_id, 1).fields
            if ref.field_id in lane_only
        } - asset_names
        assert lane_names, "the lane declares no field of its own; this test proves nothing"
        assert not lane_names & set(keys)

    def test_a_representation_only_facet_is_not_an_asset_field(self, repository):
        """EXIF `cameraMake`-style tags describe a rendition, and their read-only `title`
        would otherwise shadow the asset's editable one."""
        keys = _document(repository)["resolvableTypes"]["asset"]["keys"]
        whole = {
            mount.block_id
            for profile in PROFILES
            for mount in profile.mounts
            if block_by_id(mount.block_id).scope == "asset"
        }
        whole_names = {
            field_by_id(fid).name
            for block in SYSTEM_BLOCKS
            if block.block_id in whole
            for fid in block.field_ids
        }
        exif = block_by_namespace("embedded.exif")
        exif_only = {field_by_id(fid).name for fid in exif.field_ids} - whole_names
        assert exif_only, (
            "every EXIF field is also on an asset-scope block; this test proves nothing"
        )
        assert not exif_only & set(keys)

    def test_a_broken_profile_does_not_hide_the_others(self, repository):
        port = BlockCapabilitiesPort(repository)
        real = port._compile
        calls = {"n": 0}

        def _flaky(tenant_id, profile):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("unreadable mount")
            return real(tenant_id, profile)

        with patch.object(port, "_compile", side_effect=_flaky):
            names = {f.name for f in port.resolve_asset_fields(_TENANT)}
        assert "title" in names


class TestTheRepresentationFamily:
    def test_the_seeded_embedded_facets_populate_it(self, repository):
        """The image profile mounts `embedded.exif`, a representation-scope block, so its
        fields are listed for renditions rather than for the asset."""
        family = _document(repository)["resolvableTypes"]["representation"]
        exif = block_by_namespace("embedded.exif")
        exif_names = {field_by_id(fid).name for fid in exif.field_ids}
        assert exif_names & set(family["keys"])

    def test_a_port_that_reports_fields_gets_one(self, repository):
        from domain.capabilities import CapabilityField

        port = BlockCapabilitiesPort(repository)
        port.resolve_representation_fields = lambda _t: [
            CapabilityField(name="make", field_type="string", filterable=True)
        ]
        family = build_capabilities_document(_TENANT, port)["resolvableTypes"]["representation"]
        assert family["kind"] == "resourceFamily"
        assert family["resolver"] is None
        assert set(family["keys"]) == {"id", "make"}


class TestTheRouteServesWhatItBuilt:
    def test_the_etag_is_the_built_document_hash(self, repository):
        from api.app import app
        from api.routes import capabilities

        ctx = MagicMock(tenant_id=_TENANT, metadata_grants=[], metadata_grants_json="")
        event = {
            "httpMethod": "GET",
            "path": "/schemas/capabilities",
            "resource": "/schemas/capabilities",
            "headers": {},
            "queryStringParameters": None,
            "pathParameters": None,
            "body": None,
            "isBase64Encoded": False,
            "requestContext": {"stage": "test", "requestId": "r", "identity": {}},
        }
        with (
            patch.object(capabilities, "_repository", repository),
            patch.object(capabilities, "get_current_context", return_value=ctx),
        ):
            result = app.resolve(event, MagicMock())
        body = json.loads(result["body"])
        expected = compute_document_hash(_document(repository), _TENANT)
        assert result["statusCode"] == 200
        assert body["meta"]["contentHash"] == expected
        assert "person" in body["data"]["resolvableTypes"]


class TestTheStoredProjectionIsGone:
    def test_no_projection_worker_or_store_ships(self):
        assert not (_SCHEMA_SRC / "workers" / "project_capabilities").exists()
        assert not (_SCHEMA_SRC / "infra" / "capabilities_store.py").exists()

    def test_no_repository_reads_or_writes_a_capabilities_record(self):
        legacy = pytest.importorskip("infra.repositories")
        for name in (
            "get_capabilities_record",
            "get_capabilities_content_hash",
            "put_capabilities_record",
        ):
            assert not hasattr(legacy.SchemaRepository, name), name
            assert not hasattr(RecordRepository, name), name
