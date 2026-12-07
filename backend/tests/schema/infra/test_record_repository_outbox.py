"""The repository writes a record and its events' outbox rows in one transaction.

moto, the real ``RecordRepository``, a schema table and an outbox table. Each write that
carries ``outbox=[...]`` either commits the record AND the rows, or neither.
"""

from __future__ import annotations

import boto3
import pytest
from domain.errors import StalePreconditionError
from domain.events import BlockDeprecated, PathRemovalRequested
from domain.identifiers import BLOCK_PREFIX, MOUNT_PREFIX, PROFILE_PREFIX, mint_id
from domain.records import Block, Mount, SchemaProfile
from domain.vocabulary import Cardinality, MountKind, Origin, Plane, Scope
from infra.events import record
from infra.record_repository import RecordRepository
from moto import mock_aws

from tests.schema.infra.test_conditional_profile_writes import TABLE_NAME, _create_table

OUTBOX = "test-schema-outbox"
TENANT = "t-123"


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        dynamodb.create_table(
            TableName=OUTBOX,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb)


def _rows() -> list[dict]:
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(OUTBOX)
    return table.scan(ConsistentRead=True)["Items"]


def _profile() -> SchemaProfile:
    return SchemaProfile(
        profile_id=mint_id(PROFILE_PREFIX),
        display_name="Video",
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        revision=1,
    )


def _mount(block_id: str) -> Mount:
    return Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block_id,
        major=1,
        kind=MountKind.PATH,
        path="technical.video",
        cardinality=Cardinality.ONE,
    )


def _removal(profile: SchemaProfile, mount: Mount) -> PathRemovalRequested:
    return PathRemovalRequested(
        tenant_id=TENANT,
        profile_id=profile.profile_id,
        mount_id=mount.mount_id,
        block_id=mount.block_id,
        major=1,
        profile_revision=profile.revision + 1,
        removed_paths=[{"path": "technical.video", "disposition": "removed"}],
    )


def _bumped(profile: SchemaProfile, by: int = 1) -> SchemaProfile:
    return profile.model_copy(update={"revision": profile.revision + by})


class TestMountDelete:
    def test_the_removal_and_its_announcement_commit_together(self, repo):
        profile = _profile()
        repo.put_profile(TENANT, profile)
        mount = _mount(mint_id(BLOCK_PREFIX))
        repo.commit_profile_change(
            TENANT, _bumped(profile), expected_revision=1, create_mounts=[mount]
        )

        at_two = _bumped(profile)
        entry = record(_removal(at_two, mount))
        repo.commit_profile_change(
            TENANT, _bumped(at_two), expected_revision=2, delete_mounts=[mount], outbox=[entry]
        )
        assert repo.list_mounts(TENANT, profile.profile_id) == []
        rows = _rows()
        assert [r["event_id"] for r in rows] == [entry.event.event_id]
        assert rows[0]["detail_type"] == "PathRemovalRequested"

    def test_a_stale_delete_records_nothing(self, repo):
        profile = _profile()
        repo.put_profile(TENANT, profile)
        mount = _mount(mint_id(BLOCK_PREFIX))
        repo.commit_profile_change(
            TENANT, _bumped(profile), expected_revision=1, create_mounts=[mount]
        )

        entry = record(_removal(profile, mount))
        with pytest.raises(StalePreconditionError):
            repo.commit_profile_change(
                TENANT, _bumped(profile), expected_revision=1, delete_mounts=[mount], outbox=[entry]
            )
        assert len(repo.list_mounts(TENANT, profile.profile_id)) == 1
        assert _rows() == []


class TestBlockWrites:
    def _block(self) -> Block:
        return Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace="acme.editorial",
            scope=Scope.ASSET,
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
        )

    def test_a_status_change_and_its_event_commit_together(self, repo):
        block = repo.put_block(TENANT, self._block())
        entry = record(BlockDeprecated(block_id=block.block_id, tenant_id=TENANT))
        repo.set_block_status(TENANT, block, "deprecated", "2026-12-01T00:00:00Z", outbox=[entry])
        assert str(repo.get_block(TENANT, block.block_id).status) == "deprecated"
        assert [r["event_id"] for r in _rows()] == [entry.event.event_id]

    def test_a_stale_put_records_nothing(self, repo):
        block = repo.put_block(TENANT, self._block())
        repo.put_block(TENANT, block)  # someone else's edit moves the revision on
        entry = record(BlockDeprecated(block_id=block.block_id, tenant_id=TENANT))
        with pytest.raises(StalePreconditionError):
            repo.put_block(TENANT, block, expected_revision=block.revision, outbox=[entry])
        assert _rows() == []

    def test_a_re_announcement_is_recorded_alone(self, repo):
        entry = record(BlockDeprecated(block_id="blk-1", tenant_id=TENANT))
        repo.record_events([entry])
        assert [r["event_id"] for r in _rows()] == [entry.event.event_id]


def test_without_an_outbox_table_the_write_is_the_plain_single_write(repo, monkeypatch):
    """A local run or unit test with no outbox configured still writes the record."""
    monkeypatch.delenv("OUTBOX_TABLE_NAME")
    block = Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace="acme.plain",
        scope=Scope.ASSET,
        plane=Plane.ASSET,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
    )
    entry = record(BlockDeprecated(block_id=block.block_id, tenant_id=TENANT))
    repo.put_block(TENANT, block, outbox=[entry])
    assert repo.get_block(TENANT, block.block_id) is not None
    assert _rows() == []
