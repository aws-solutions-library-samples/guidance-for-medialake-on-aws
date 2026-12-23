"""`GET /schemas/capabilities` is built from block records on every read.

The stored per-tenant projection, its rebuild worker, the S3 spill and the system-catalog
staleness stamp are gone. What replaced them must answer the questions they answered, from
the blocks directly:

* a tenant's own `scope=entity` block is a resolvable type (a template-imported type was
  missing from the stored projection, which only enumerated legacy schema records);
* an archived type drops, a deprecated one is flagged;
* the asset family carries the fields of the asset blocks that apply — not the segment
  lanes, and not the representation-only embedded facets;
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
    SYSTEM_BLOCKS,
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
        assert not {"part-of", "depicts", "same-as", "based-in"} & set(types)

    def test_no_value_leaks(self, repository):
        """The closed identity vocabulary is a value list; the document is structural."""
        rendered = json.dumps(_document(repository))
        assert "human_person" not in rendered


class TestTheAssetFamilyIsBuiltFromBlocks:
    def test_it_carries_the_asset_block_fields(self, repository):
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
        whole_names = {
            field_by_id(fid).name
            for block in SYSTEM_BLOCKS
            if block.scope == "asset" and block.plane == "asset"
            for fid in block.field_ids
        }
        exif = block_by_namespace("embedded.exif")
        exif_only = {field_by_id(fid).name for fid in exif.field_ids} - whole_names
        assert exif_only, (
            "every EXIF field is also on an asset-scope block; this test proves nothing"
        )
        assert not exif_only & set(keys)

    def test_a_block_that_does_not_resolve_does_not_hide_the_others(self, repository):
        import infra.block_capabilities as module

        real = module.resolve_block_major
        calls = {"n": 0}

        def _flaky(block, version):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("unreadable block")
            return real(block, version)

        port = BlockCapabilitiesPort(repository)
        with patch.object(module, "resolve_block_major", side_effect=_flaky):
            names = {f.name for f in port.resolve_asset_fields(_TENANT)}
        assert len(names) > 5

    def test_it_narrows_to_the_blocks_that_apply_to_a_media_type(self, repository):
        port = BlockCapabilitiesPort(repository)
        everything = {f.name for f in port.resolve_asset_fields(_TENANT)}
        video = {f.name for f in port.resolve_asset_fields(_TENANT, media_type="video")}
        image = {f.name for f in port.resolve_asset_fields(_TENANT, media_type="image")}
        # `technical.video` applies to video only; `technical.image` to image only.
        # `technical.general` applies to every media type and carries `duration`.
        video_only = {
            field_by_id(fid).name for fid in block_by_namespace("technical.video").field_ids
        } - {
            field_by_id(fid).name
            for ns in ("technical.image", "technical.general")
            for fid in block_by_namespace(ns).field_ids
        }
        assert video_only and video_only <= video and not video_only & image
        assert video <= everything and image <= everything

    def test_a_block_that_applies_to_every_media_type_appears(self, repository):
        """`editorial.interviews-committed` has an empty `applies_to`, so it shows for every
        media type."""
        names = {f.name for f in BlockCapabilitiesPort(repository).resolve_asset_fields(_TENANT)}
        committed = {
            field_by_id(fid).name
            for fid in block_by_namespace("editorial.interviews-committed").field_ids
        }
        assert committed <= names

    def test_a_segment_plane_block_stays_out_of_every_narrowing(self, repository):
        port = BlockCapabilitiesPort(repository)
        shots = {field_by_id(fid).name for fid in block_by_namespace("video.shots").field_ids} - {
            field_by_id(fid).name for fid in block_by_namespace("descriptive.base").field_ids
        }
        for media_type in (None, "video"):
            names = {f.name for f in port.resolve_asset_fields(_TENANT, media_type=media_type)}
            assert not shots & names


class TestTheRepresentationFamily:
    def test_the_seeded_embedded_facets_populate_it(self, repository):
        """`embedded.exif` is a representation-scope block, so its fields are listed for
        renditions rather than for the asset."""
        family = _document(repository)["resolvableTypes"]["representation"]
        exif = block_by_namespace("embedded.exif")
        exif_names = {field_by_id(fid).name for fid in exif.field_ids}
        assert exif_names & set(family["keys"])

    def test_it_narrows_by_media_type_and_leaves_the_keys_contract_alone(self, repository):
        port = BlockCapabilitiesPort(repository)
        image = {f.name for f in port.resolve_representation_fields(_TENANT, media_type="image")}
        audio = {f.name for f in port.resolve_representation_fields(_TENANT, media_type="audio")}
        exif = {field_by_id(fid).name for fid in block_by_namespace("embedded.exif").field_ids}
        id3 = {field_by_id(fid).name for fid in block_by_namespace("embedded.id3").field_ids}
        assert exif <= image
        assert id3 <= audio
        assert (exif - id3) and not (exif - id3) & audio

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


def _route(repository: RecordRepository, query: dict[str, str] | None = None) -> dict[str, Any]:
    """Call ``GET /schemas/capabilities`` through the app with ``query``."""
    from api.app import app
    from api.routes import capabilities

    ctx = MagicMock(tenant_id=_TENANT, metadata_grants=[], metadata_grants_json="")
    event = {
        "httpMethod": "GET",
        "path": "/schemas/capabilities",
        "resource": "/schemas/capabilities",
        "headers": {},
        "queryStringParameters": query,
        "pathParameters": None,
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {"stage": "test", "requestId": "r", "identity": {}},
    }
    with (
        patch.object(capabilities, "_repository", repository),
        patch.object(capabilities, "get_current_context", return_value=ctx),
    ):
        return app.resolve(event, MagicMock())


def _namespace_names(namespace: str) -> set[str]:
    return {field_by_id(fid).name for fid in block_by_namespace(namespace).field_ids}


class TestTheRouteServesWhatItBuilt:
    def test_the_etag_is_the_built_document_hash(self, repository):
        result = _route(repository)
        body = json.loads(result["body"])
        expected = compute_document_hash(_document(repository), _TENANT)
        assert result["statusCode"] == 200
        assert body["meta"]["contentHash"] == expected
        assert "person" in body["data"]["resolvableTypes"]

    def test_media_type_narrows_the_asset_family(self, repository):
        """`?mediaType=` reaches the builder: `technical.video` fields show for video and
        not for image, and the two documents hash differently."""
        video_only = _namespace_names("technical.video") - (
            _namespace_names("technical.image") | _namespace_names("technical.general")
        )
        assert video_only

        video = _route(repository, {"mediaType": "video"})
        image = _route(repository, {"mediaType": "image"})
        assert video["statusCode"] == image["statusCode"] == 200
        video_body, image_body = json.loads(video["body"]), json.loads(image["body"])
        video_keys = set(video_body["data"]["resolvableTypes"]["asset"]["keys"])
        image_keys = set(image_body["data"]["resolvableTypes"]["asset"]["keys"])
        assert video_only <= video_keys
        assert not video_only & image_keys
        assert video_body["meta"]["contentHash"] != image_body["meta"]["contentHash"]

    @pytest.mark.parametrize("bad", ["videos", "VIDEO", "proxy/video"])
    def test_an_unknown_media_type_is_422_not_the_unnarrowed_document(self, repository, bad):
        result = _route(repository, {"mediaType": bad})
        assert result["statusCode"] == 422
        assert json.loads(result["body"])["error"]["field"] == "mediaType"

    @pytest.mark.parametrize("bad", ["proxy", "nonsense/video"])
    def test_an_unknown_purpose_is_422_naming_the_parameter(self, repository, bad):
        result = _route(repository, {"purpose": bad})
        assert result["statusCode"] == 422
        assert json.loads(result["body"])["error"]["field"] == "purpose"


class TestTheStoredProjectionIsGone:
    def test_no_projection_worker_or_store_ships(self):
        assert not (_SCHEMA_SRC / "workers" / "project_capabilities").exists()
        assert not (_SCHEMA_SRC / "infra" / "capabilities_store.py").exists()

    def test_no_repository_reads_or_writes_a_capabilities_record(self):
        # ``infra.repositories`` (the legacy SchemaRepository) is gone from src, so its half
        # of this check was an importorskip that always skipped. What is left is the
        # current repository.
        for name in (
            "get_capabilities_record",
            "get_capabilities_content_hash",
            "put_capabilities_record",
        ):
            assert not hasattr(RecordRepository, name), name
