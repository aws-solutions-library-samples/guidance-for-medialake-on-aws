"""The block routes of the structure phase: ``appliesTo``, extension blocks, copy as a fork,
delete and impact.

Drives the route functions through the same harness as ``test_blocks_routes.py``, with the
repository patched per call.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from domain.records import Block, BlockConfig, BlockVersion, VariantOf
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

import tests.schema.api.test_blocks_routes as base

_BLOCK = base._BLOCK
_event = base._event
_resolve = base._resolve


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    ctx.has_permission.return_value = True
    with (
        patch("api.routes.blocks.get_current_context", return_value=ctx),
        patch("api.routes.fields.get_current_context", return_value=ctx),
    ):
        yield ctx


def _block(**kwargs: Any) -> Block:
    return base._block(**kwargs)


def _recorder(created: list[Block], configs: list[BlockConfig]):
    """A stand-in for the one transaction: it records the block and the config it would write."""

    def _write(claim_tenant, tenant, block, *, applies_to=(), **_k):
        created.append(block)
        if applies_to:
            configs.append(BlockConfig(applies_to=list(applies_to)))
        return block

    return _write


def _create(body: dict[str, Any]):
    created: list[Block] = []
    configs: list[BlockConfig] = []
    with patch(
        "api.routes.blocks._repository.create_block_with_claim",
        side_effect=_recorder(created, configs),
    ):
        status, resp, _ = _resolve(_event("POST", "/schemas/blocks", body))
    return status, resp, created, configs


class TestAppliesToOnCreate:
    def test_an_asset_block_takes_media_types(self, context):
        status, resp, _, configs = _create(
            {"namespace": "acme.x", "plane": "asset", "appliesTo": ["video", "audio"]}
        )
        assert status == 201, resp
        assert resp["data"]["appliesTo"] == ["video", "audio"]
        assert configs[0].applies_to == ["video", "audio"]

    def test_an_unknown_media_type_is_refused(self, context):
        status, resp, created, _ = _create(
            {"namespace": "acme.x", "plane": "asset", "appliesTo": ["film"]}
        )
        assert status == 422 and not created
        assert "appliesTo" in json.dumps(resp)

    def test_a_representation_block_takes_media_types_and_purposes(self, context):
        status, _, _, configs = _create(
            {
                "namespace": "acme.facet",
                "plane": "asset",
                "scope": "representation",
                "appliesTo": ["image", "proxy/video"],
            }
        )
        assert status == 201
        assert configs[0].applies_to == ["image", "proxy/video"]

    def test_a_relationship_block_applies_to_nothing(self, context):
        status, _, created, _ = _create(
            {
                "namespace": "relationship.cites",
                "plane": "asset",
                "scope": "relationship",
                "appliesTo": ["person"],
            }
        )
        assert status == 422 and not created

    def test_no_config_row_is_written_without_appliesTo(self, context):
        status, resp, _, configs = _create({"namespace": "acme.x", "plane": "asset"})
        assert status == 201
        assert resp["data"]["appliesTo"] == []
        assert configs == []


class TestExtensionBlocks:
    def test_an_entity_block_with_applies_to_is_an_extension_with_a_free_namespace(self, context):
        status, resp, created, configs = _create(
            {
                "namespace": "acme.credits",
                "plane": "asset",
                "scope": "entity",
                "appliesTo": ["person"],
            }
        )
        assert status == 201, resp
        assert created[0].namespace == "acme.credits"
        assert configs[0].applies_to == ["person"]

    def test_the_ontology_rule_still_binds_a_block_that_defines_a_type(self, context):
        status, resp, created, _ = _create(
            {"namespace": "acme.credits", "plane": "asset", "scope": "entity"}
        )
        assert status == 422 and not created
        assert "SCHEMA-069" in json.dumps(resp)

    @pytest.mark.parametrize("namespace", ["entity.credits", "relationship.credits", "one"])
    def test_an_extension_namespace_cannot_pose_as_a_type(self, context, namespace):
        status, _, created, _ = _create(
            {
                "namespace": namespace,
                "plane": "asset",
                "scope": "entity",
                "appliesTo": ["person"],
            }
        )
        assert status == 422 and not created

    def test_applies_to_cannot_move_between_empty_and_non_empty_on_an_entity_block(self, context):
        for stored, submitted in ((["person"], []), ([], ["person"])):
            block = _block(namespace="acme.credits", scope=Scope.ENTITY)
            config = BlockConfig(applies_to=stored)
            with (
                patch("api.routes.blocks._repository.get_block", return_value=block),
                patch("api.routes.blocks._repository.get_block_config", return_value=config),
                patch("api.routes.blocks._repository.put_block_config") as put,
            ):
                from api.routes.blocks import _serialize_config
                from preconditions import compute_etag

                status, resp, _ = _resolve(
                    _event(
                        "PATCH",
                        f"/schemas/blocks/{_BLOCK}/config",
                        {"appliesTo": submitted},
                        headers={"If-Match": compute_etag(_serialize_config(config))},
                    )
                )
            assert status == 422, resp
            assert "SCHEMA-044" in json.dumps(resp)
            put.assert_not_called()

    def test_an_extension_may_change_which_types_it_names(self, context):
        block = _block(namespace="acme.credits", scope=Scope.ENTITY)
        config = BlockConfig(applies_to=["person"])
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch(
                "api.routes.blocks._repository.put_block_config_and_bump_publish_seq",
                side_effect=lambda t, b, c, **_k: (c, b.publish_seq + 1),
            ) as put,
        ):
            from api.routes.blocks import _serialize_config
            from preconditions import compute_etag

            status, resp, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"appliesTo": ["person", "character"]},
                    headers={"If-Match": compute_etag(_serialize_config(config))},
                )
            )
        assert status == 200, resp
        assert resp["data"]["appliesTo"] == ["person", "character"]
        assert put.call_args.args[2].applies_to == ["person", "character"]


class TestAppliesToInPlace:
    def test_the_config_reads_and_changes_it_in_place(self, context):
        block = _block()
        config = BlockConfig(applies_to=["video"])
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
        ):
            status, resp, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/config"))
        assert status == 200 and resp["data"]["appliesTo"] == ["video"]

        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch(
                "api.routes.blocks._repository.put_block_config_and_bump_publish_seq",
                side_effect=lambda t, b, c, **_k: (c, b.publish_seq + 1),
            ),
        ):
            from api.routes.blocks import _serialize_config
            from preconditions import compute_etag

            status, resp, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"appliesTo": ["video", "image"]},
                    headers={"If-Match": compute_etag(_serialize_config(config))},
                )
            )
        assert status == 200 and resp["data"]["appliesTo"] == ["video", "image"]

    def test_it_is_validated_by_scope(self, context):
        block = _block(scope=Scope.RELATIONSHIP, namespace="relationship.cites")
        config = BlockConfig()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch("api.routes.blocks._repository.put_block_config") as put,
        ):
            from api.routes.blocks import _serialize_config
            from preconditions import compute_etag

            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"appliesTo": ["video"]},
                    headers={"If-Match": compute_etag(_serialize_config(config))},
                )
            )
        assert status == 422
        put.assert_not_called()


class TestCopyOfASystemBlockIsAFork:
    def _run(self, source: Block):
        created: list[Block] = []
        with (
            patch("api.routes.blocks._repository.get_block", return_value=source),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: created.append(b) or b,
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
            patch("api.routes.blocks._repository.record_block_superseded") as superseded,
            patch("api.routes.blocks._repository.set_block_status") as status_change,
            patch("api.routes.blocks._repository.put_block") as put_block,
            patch("api.routes.blocks.record_event") as event,
        ):
            status, resp, _ = _resolve(
                _event("POST", f"/schemas/blocks/{_BLOCK}/copy", {"namespace": "acme.mine"})
            )
        return status, resp, created, superseded, status_change, put_block, event

    def test_a_tenant_forks_a_system_block_and_the_source_is_untouched(self, context):
        source = _block(namespace="technical.audio", origin=Origin.SYSTEM)
        status, resp, created, superseded, status_change, put_block, event = self._run(source)
        assert status == 201, resp
        [fork] = created
        assert fork.origin is Origin.TENANT and fork.owner_tenant_id == "t-acme"
        assert fork.namespace == "acme.mine" and fork.block_id != source.block_id
        assert fork.supersedes is None
        assert resp["data"]["superseded"] is None
        superseded.assert_not_called()
        status_change.assert_not_called()
        event.assert_not_called()

    def test_a_copy_inside_a_tenant_behaves_as_before(self, context):
        status, resp, created, superseded, *_ = self._run(_block(namespace="acme.editorial"))
        assert status == 201, resp
        superseded.assert_called_once()
        assert created[0].supersedes == _BLOCK

    def test_the_fork_carries_the_applies_to_of_a_source(self, context):
        source = _block(namespace="entity.person", scope=Scope.ENTITY, origin=Origin.SYSTEM)
        created: list[Block] = []
        configs: list[BlockConfig] = []
        with (
            patch("api.routes.blocks._repository.get_block", return_value=source),
            patch(
                "api.routes.blocks._repository.get_block_config",
                return_value=BlockConfig(applies_to=["person"]),
            ),
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=_recorder(created, configs),
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, _, _ = _resolve(
                _event("POST", f"/schemas/blocks/{_BLOCK}/copy", {"namespace": "acme.credits"})
            )
        assert status == 201
        assert configs[0].applies_to == ["person"]


class TestDelete:
    def test_a_block_never_published_is_deleted(self, context):
        draft = BlockVersion(block_id=_BLOCK, major=1, status=VersionStatus.DRAFT)
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[draft]),
            patch("api.routes.blocks._repository.delete_block") as delete,
        ):
            status, resp, _ = _resolve(_event("DELETE", f"/schemas/blocks/{_BLOCK}"))
        assert status == 200 and resp["data"]["deleted"] is True
        delete.assert_called_once()

    @pytest.mark.parametrize(
        "status_value", [VersionStatus.ACTIVE, VersionStatus.DEPRECATED, VersionStatus.ARCHIVED]
    )
    def test_a_published_block_is_409(self, context, status_value):
        published = BlockVersion(block_id=_BLOCK, major=1, status=status_value)
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[published]),
            patch("api.routes.blocks._repository.delete_block") as delete,
        ):
            status, resp, _ = _resolve(_event("DELETE", f"/schemas/blocks/{_BLOCK}"))
        assert status == 409
        assert "SCHEMA-075" in json.dumps(resp)
        delete.assert_not_called()

    def test_a_system_block_cannot_be_deleted_by_a_tenant(self, context):
        context.has_permission.return_value = False
        with (
            patch(
                "api.routes.blocks._repository.get_block",
                return_value=_block(origin=Origin.SYSTEM),
            ),
            patch("api.routes.blocks._repository.delete_block") as delete,
        ):
            status, _, _ = _resolve(_event("DELETE", f"/schemas/blocks/{_BLOCK}"))
        assert status == 403
        delete.assert_not_called()

    def _field_event(self, field_id: str):
        return _event("DELETE", f"/schemas/fields/{field_id}")

    def test_an_unused_field_is_deleted(self, context):
        from domain.records import Field

        field = Field(field_id="fld-x", type="string", owner_tenant_id="t-acme")
        with (
            patch("api.routes.fields._repository.get_field", return_value=field),
            patch("api.routes.fields._repository.published_versions_using_field", return_value=[]),
            patch("api.routes.fields._repository.delete_field") as delete,
        ):
            status, resp, _ = _resolve(self._field_event("fld-x"))
        assert status == 200 and resp["data"]["deleted"] is True
        delete.assert_called_once()

    def test_a_field_a_published_version_uses_is_409(self, context):
        from domain.records import Field

        field = Field(
            field_id="fld-x",
            type="string",
            owner_tenant_id="t-acme",
        )
        with (
            patch("api.routes.fields._repository.get_field", return_value=field),
            # The version rows name the field; the field record carries no stamp.
            patch(
                "api.routes.fields._repository.published_versions_using_field",
                return_value=["blk-1@1.0.0"],
            ),
            patch("api.routes.fields._repository.delete_field") as delete,
        ):
            status, resp, _ = _resolve(self._field_event("fld-x"))
        assert status == 409
        assert "SCHEMA-075" in json.dumps(resp)
        assert "blk-1@1.0.0" in json.dumps(resp)
        delete.assert_not_called()

    def test_a_system_field_is_never_deleted_even_by_the_platform(self, context):
        """A tenant's published version may use it, and that is not visible from one partition."""
        from domain.records import Field

        # The platform principal: the default tenant, holding platform schema authority.
        context.tenant_id = "default"
        context.has_permission.return_value = True
        field = Field(field_id="fld-sys", type="string", origin=Origin.SYSTEM)
        with (
            patch("api.routes.fields._repository.get_field", return_value=field),
            patch("api.routes.fields._repository.published_versions_using_field", return_value=[]),
            patch("api.routes.fields._repository.delete_field") as delete,
        ):
            status, resp, _ = _resolve(self._field_event("fld-sys"))
        assert status == 409
        assert "SCHEMA-075" in json.dumps(resp)
        delete.assert_not_called()


class TestImpact:
    def test_it_lists_live_versions_extensions_lanes_and_history(self, context):
        person = _block(namespace="entity.person", scope=Scope.ENTITY)
        extension = _block(namespace="acme.credits", scope=Scope.ENTITY).model_copy(
            update={"block_id": "blk-ext"}
        )
        lane = _block(namespace="acme.lane").model_copy(
            update={
                "block_id": "blk-lane",
                "variant_of": VariantOf(block_id=_BLOCK, method="pegasus"),
                "plane": Plane.SEGMENT,
            }
        )
        versions = [
            BlockVersion(block_id=_BLOCK, major=1, status=VersionStatus.ARCHIVED),
            BlockVersion(block_id=_BLOCK, major=2, status=VersionStatus.SUPERSEDED),
            BlockVersion(block_id=_BLOCK, major=2, minor=1, status=VersionStatus.ACTIVE),
        ]
        with (
            patch("api.routes.blocks._repository.get_block", return_value=person),
            patch("api.routes.blocks._repository.list_block_versions", return_value=versions),
            patch(
                "api.routes.blocks._repository.list_blocks",
                return_value=[person, extension, lane],
            ),
            patch(
                "api.routes.blocks._repository.list_block_configs",
                return_value={"blk-ext": BlockConfig(applies_to=["person"])},
            ),
            patch(
                "api.routes.blocks._repository.list_block_name_history",
                return_value=[{"revision": 1, "name": "Person"}],
            ),
        ):
            status, resp, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/impact"))
        assert status == 200, resp
        data = resp["data"]
        # One entry per live major, its live row named by the full version; the superseded
        # 2.0.0 and the archived major 1 are not listed.
        assert data["liveVersions"] == [{"major": 2, "version": "2.1.0", "status": "active"}]
        assert data["extensions"] == [{"blockId": "blk-ext", "namespace": "acme.credits"}]
        assert data["variantLanes"] == [
            {"blockId": "blk-lane", "namespace": "acme.lane", "method": "pegasus"}
        ]
        assert data["nameHistory"] == [{"revision": 1, "name": "Person"}]

    def test_a_major_narrows_the_live_versions(self, context):
        versions = [
            BlockVersion(block_id=_BLOCK, major=1, status=VersionStatus.DEPRECATED),
            BlockVersion(block_id=_BLOCK, major=2, status=VersionStatus.ACTIVE),
        ]
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.list_block_versions", return_value=versions),
            patch("api.routes.blocks._repository.list_blocks", return_value=[]),
            patch("api.routes.blocks._repository.list_block_configs", return_value={}),
            patch("api.routes.blocks._repository.list_block_name_history", return_value=[]),
        ):
            _, resp, _ = _resolve(
                _event("GET", f"/schemas/blocks/{_BLOCK}/impact", query={"major": "1"})
            )
        assert resp["data"]["liveVersions"] == [
            {"major": 1, "version": "1.0.0", "status": "deprecated"}
        ]

    def test_it_reads_nothing_outside_the_schema_service(self):
        from pathlib import Path

        import api.routes.blocks as module

        source = Path(module.__file__).read_text(encoding="utf-8")
        body = source[source.index("def get_block_impact") : source.index("def copy_block")]
        code = body.split('"""')[2]  # the docstring names other services; the code must not
        for other in ("boto3", "requests", "urllib", "http", "_gateway", "collections_"):
            assert other not in code, other
        # Every read is a call on the schema repository.
        reads = [
            line for line in code.splitlines() if " _repository." in line or "= _repository" in line
        ]
        reads = [line for line in reads if "(" in line]
        assert reads and all("_repository." in line for line in reads), reads

    def test_a_missing_block_is_404(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=None):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/impact"))
        assert status == 404


def test_a_status_value_exists_for_every_published_state() -> None:
    """The delete rule keys on 'anything but draft'; a new status would be published too."""
    assert {s.value for s in VersionStatus} - {"draft"} == {
        "active",
        "superseded",
        "deprecated",
        "archived",
    }
    assert BlockStatus.ACTIVE


class TestForkOfASystemBlockAgainstARealTable:
    """Through the repository on a moto table: the system rows are byte-identical afterwards."""

    def test_the_system_rows_are_untouched_and_the_fork_is_the_tenants(self, context):
        import boto3
        from domain.records import BlockFieldReference
        from infra.constants import SK_BLOCK, SYSTEM_TENANT_ID
        from infra.record_repository import RecordRepository
        from moto import mock_aws

        from shared_utilities import build_tenant_pk
        from tests.schema.infra.test_conditional_writes import TABLE_NAME, _create_table

        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            repo = RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb)
            system = Block(
                block_id=_BLOCK,
                namespace="technical.audio",
                plane=Plane.ASSET,
                scope=Scope.ASSET,
                origin=Origin.SYSTEM,
                latest_major=1,
                display_name="Audio",
            )
            repo.claim_namespace(SYSTEM_TENANT_ID, system.namespace, system.block_id)
            repo.put_block(SYSTEM_TENANT_ID, system)
            repo.put_block_version(
                SYSTEM_TENANT_ID,
                BlockVersion(
                    block_id=_BLOCK,
                    major=1,
                    status=VersionStatus.ACTIVE,
                    fields=[BlockFieldReference(field_id="fld-1", name="codec")],
                ),
            )

            def snapshot() -> dict:
                items = repo.table.query(
                    KeyConditionExpression="PK = :pk",
                    ExpressionAttributeValues={":pk": build_tenant_pk(SYSTEM_TENANT_ID)},
                )["Items"]
                return {i["SK"]: json.dumps(i, default=str, sort_keys=True) for i in items}

            before = snapshot()
            with patch("api.routes.blocks._repository", repo):
                status, resp, _ = _resolve(
                    _event("POST", f"/schemas/blocks/{_BLOCK}/copy", {"namespace": "acme.audio"})
                )
            assert status == 201, resp
            assert snapshot() == before
            fork_id = resp["data"]["block"]["blockId"]
            fork = repo.table.get_item(
                Key={"PK": build_tenant_pk("t-acme"), "SK": SK_BLOCK.format(block_id=fork_id)}
            )["Item"]
            assert fork["origin"] == "tenant" and fork["owner_tenant_id"] == "t-acme"
            assert fork["namespace"] == "acme.audio" and fork_id != _BLOCK
