"""The repository writes a record and its events' outbox rows in one transaction.

moto, the real ``RecordRepository``, a schema table and an outbox table. Each write that
carries ``outbox=[...]`` either commits the record AND the rows, or neither.
"""

from __future__ import annotations

import boto3
import pytest
from domain.errors import StalePreconditionError
from domain.events import BlockDeprecated
from domain.identifiers import BLOCK_PREFIX, mint_id
from domain.records import Block
from domain.vocabulary import Origin, Plane, Scope
from infra.events import record
from infra.record_repository import RecordRepository
from moto import mock_aws

from tests.schema.infra.test_conditional_writes import TABLE_NAME, _create_table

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


class TestSettingsWrite:
    """A settings change that affects an index raises ``publish_seq`` with the config write."""

    def _block(self, repo) -> Block:
        return repo.put_block(
            TENANT,
            Block(
                block_id=mint_id(BLOCK_PREFIX),
                namespace="acme.editorial",
                scope=Scope.ASSET,
                plane=Plane.ASSET,
                origin=Origin.TENANT,
                owner_tenant_id=TENANT,
                publish_seq=4,
            ),
        )

    def _event(self, block: Block, seq: int):
        from domain.events import BlockSettingsUpdated

        return record(
            BlockSettingsUpdated(
                block_id=block.block_id,
                tenant_id=TENANT,
                namespace=block.namespace,
                scope="asset",
                publish_seq=seq,
                changed=["applies_to"],
            )
        )

    def test_the_config_the_counter_and_the_event_commit_together(self, repo):
        from domain.records import BlockConfig

        block = self._block(repo)
        entry = self._event(block, 5)
        stored, seq = repo.put_block_config_and_bump_publish_seq(
            TENANT,
            block,
            BlockConfig(applies_to=["video"]),
            expected_revision=0,
            outbox=[entry],
        )
        assert seq == 5 and stored.revision == 1
        assert repo.get_block(TENANT, block.block_id).publish_seq == 5
        assert repo.get_block_config(TENANT, block.block_id).applies_to == ["video"]
        assert [r["event_id"] for r in _rows()] == [entry.event.event_id]

    def test_a_concurrent_publish_cancels_the_whole_write(self, repo):
        from domain.records import BlockConfig

        block = self._block(repo)
        # A publish lands between the read and the write.
        repo.put_block(TENANT, block.model_copy(update={"publish_seq": 5}))
        with pytest.raises(StalePreconditionError):
            repo.put_block_config_and_bump_publish_seq(
                TENANT,
                block,
                BlockConfig(applies_to=["video"]),
                expected_revision=0,
                outbox=[self._event(block, 5)],
            )
        assert repo.get_block(TENANT, block.block_id).publish_seq == 5
        assert repo.get_block_config(TENANT, block.block_id) is None
        assert _rows() == []

    def test_a_stale_config_revision_cancels_the_counter_too(self, repo):
        from domain.records import BlockConfig

        block = self._block(repo)
        repo.put_block_config(TENANT, block.block_id, BlockConfig(), expected_revision=0)
        with pytest.raises(StalePreconditionError):
            repo.put_block_config_and_bump_publish_seq(
                TENANT,
                block,
                BlockConfig(applies_to=["video"]),
                expected_revision=0,
                outbox=[self._event(block, 5)],
            )
        assert repo.get_block(TENANT, block.block_id).publish_seq == 4
        assert _rows() == []
