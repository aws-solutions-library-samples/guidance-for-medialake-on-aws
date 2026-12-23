"""If-Match is a conditional write, not a compare (moto).

Block config is conditioned on its own revision, and PATCH block / PATCH field are conditioned
on the row revision when the caller sent If-Match. A lost race is ``SCHEMA-060`` (412) in every
case.

Also here: the catalog list reads page to the end and refuse past the ceiling with
``SCHEMA-066`` instead of returning a short page.
"""

from __future__ import annotations

import boto3
import pytest
from domain.errors import (
    BlockNamespaceCollisionError,
    CatalogTooLargeError,
    NotDeletableError,
    StalePreconditionError,
)
from domain.identifiers import BLOCK_PREFIX, FIELD_PREFIX, mint_id
from domain.records import Block, BlockConfig, BlockVersion, Field
from domain.vocabulary import (
    Origin,
    Plane,
    VersionStatus,
)
from infra import record_repository as record_repository_module
from infra.constants import SK_BLOCK, SK_BLOCK_CONFIG, SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository
from moto import mock_aws

from shared_utilities import build_tenant_pk

TABLE_NAME = "test-schema-table"
TENANT = "t-123"


def _create_table(dynamodb) -> None:
    """The CDK table shape: PK/SK plus GSI1 and GSI2."""
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        yield RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb)


def _raw(repo: RecordRepository, tenant_id: str, sort_key: str) -> dict:
    return repo.table.get_item(Key={"PK": build_tenant_pk(tenant_id), "SK": sort_key})["Item"]


class TestBlockConfigRevision:
    def test_two_editors_of_an_absent_config_cannot_both_win(self, repo):
        block_id = mint_id(BLOCK_PREFIX)
        repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=0)
        with pytest.raises(StalePreconditionError):
            repo.put_block_config(
                TENANT, block_id, BlockConfig(versioning_enabled=False), expected_revision=0
            )
        stored = repo.get_block_config(TENANT, block_id, consistent=True)
        assert stored.revision == 1
        assert stored.versioning_enabled is True

    def test_a_stale_revision_is_412_and_a_current_one_succeeds(self, repo):
        block_id = mint_id(BLOCK_PREFIX)
        repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=0)
        repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=1)
        with pytest.raises(StalePreconditionError):
            repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=1)
        assert repo.get_block_config(TENANT, block_id).revision == 2

    def test_a_row_without_the_attribute_reads_as_zero(self, repo):
        block_id = mint_id(BLOCK_PREFIX)
        repo.put_block_config(TENANT, block_id, BlockConfig())
        repo.table.update_item(
            Key={
                "PK": build_tenant_pk(TENANT),
                "SK": SK_BLOCK_CONFIG.format(block_id=block_id),
            },
            UpdateExpression="REMOVE revision",
        )
        assert repo.get_block_config(TENANT, block_id).revision == 0
        repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=0)
        with pytest.raises(StalePreconditionError):
            repo.put_block_config(TENANT, block_id, BlockConfig(), expected_revision=0)


# ---------------------------------------------------------------------------
# PATCH block / PATCH field — conditional when If-Match was sent
# ---------------------------------------------------------------------------


def _block() -> Block:
    return Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace="audio.technical",
        plane=Plane.ASSET,
        owner_tenant_id=TENANT,
    )


class TestBlockAndFieldRevision:
    def test_every_block_write_moves_the_revision(self, repo):
        """`latestMajor` and `status` are in the block's ETag, so the updates that move them
        must move the revision too, or a PATCH read before a publish would still match."""
        block = repo.create_block(TENANT, _block())
        assert block.revision == 1
        repo.advance_latest_major(TENANT, block.block_id, 1)
        assert repo.get_block(TENANT, block.block_id).revision == 2
        repo.set_block_status(TENANT, block, "deprecated", "2026-11-30T00:00:00Z")
        assert repo.get_block(TENANT, block.block_id).revision == 3

    def test_a_conditional_block_put_loses_to_an_intervening_write(self, repo):
        block = repo.create_block(TENANT, _block())
        read = repo.get_block(TENANT, block.block_id)
        repo.advance_latest_major(TENANT, block.block_id, 1)  # someone publishes
        with pytest.raises(StalePreconditionError):
            repo.put_block(
                TENANT,
                read.model_copy(update={"description": "x"}),
                expected_revision=read.revision,
            )
        assert repo.get_block(TENANT, block.block_id).latest_major == 1

    def test_an_unconditional_block_put_keeps_last_writer_wins(self, repo):
        """No If-Match, no condition: the templates destination driver depends on it."""
        block = repo.create_block(TENANT, _block())
        repo.advance_latest_major(TENANT, block.block_id, 1)
        stored = repo.put_block(TENANT, block.model_copy(update={"description": "x"}))
        assert stored.description == "x"

    def test_a_rename_with_a_stale_revision_is_412(self, repo):
        block = repo.create_block(TENANT, _block())
        repo.set_block_status(TENANT, block, "active", "2026-11-30T00:00:00Z")
        with pytest.raises(StalePreconditionError):
            repo.rename_block(
                TENANT, block, "New name", changed_by="u", expected_revision=block.revision
            )
        raw = _raw(repo, TENANT, SK_BLOCK.format(block_id=block.block_id))
        assert raw["display_name"] != "New name"

    def test_a_conditional_field_put_loses_to_an_intervening_write(self, repo):
        field = repo.put_field(
            TENANT,
            Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id=TENANT),
        )
        assert field.revision == 1
        repo.put_field(TENANT, field.model_copy(update={"description": "a"}), expect_new=False)
        with pytest.raises(StalePreconditionError):
            repo.put_field(
                TENANT,
                field.model_copy(update={"description": "b"}),
                expect_new=False,
                expected_revision=field.revision,
            )
        assert repo.get_field(TENANT, field.field_id).description == "a"


# ---------------------------------------------------------------------------
# C-5 — list reads page to the end, and refuse past the ceiling
# ---------------------------------------------------------------------------


class TestCatalogReadsPageToTheEnd:
    def test_a_tenants_201st_field_is_listed(self, repo):
        """The old read was one `query(Limit=200)`: the 201st row was unreachable while the
        route said `hasMore: false`."""
        for _ in range(230):
            repo.put_field(
                TENANT,
                Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id=TENANT),
            )
        assert len(repo.list_fields(TENANT)) == 230

    def test_the_read_follows_last_evaluated_key(self, repo, monkeypatch):
        """Force one-row pages, so the loop (not one big page) is what returns them all."""
        for _ in range(5):
            repo.put_field(
                TENANT,
                Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id=TENANT),
            )
        real_query = repo.table.query
        calls: list[dict] = []

        def one_row_pages(**params):
            calls.append(params)
            return real_query(**{**params, "Limit": 1})

        monkeypatch.setattr(repo.table, "query", one_row_pages)
        assert len(repo.list_fields(TENANT)) == 5
        assert len(calls) >= 6  # five tenant pages plus the empty tail, then the system read

    def test_past_the_ceiling_the_read_refuses_rather_than_truncating(self, repo, monkeypatch):
        monkeypatch.setattr(record_repository_module, "MAX_TENANT_CATALOG_SIZE", 3)
        for _ in range(4):
            repo.put_field(
                TENANT,
                Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id=TENANT),
            )
        with pytest.raises(CatalogTooLargeError) as exc:
            repo.list_fields(TENANT)
        assert exc.value.error_code == "SCHEMA-066"
        assert exc.value.status_code == 422

    def test_the_system_read_has_its_own_ceiling(self, repo, monkeypatch):
        monkeypatch.setattr(record_repository_module, "MAX_SYSTEM_CATALOG_SIZE", 2)
        for _ in range(3):
            repo.put_field(
                SYSTEM_TENANT_ID,
                Field(field_id=mint_id(FIELD_PREFIX), type="string", origin=Origin.SYSTEM),
            )
        with pytest.raises(CatalogTooLargeError):
            repo.list_fields(TENANT)

    def test_block_listing_pages_with_and_without_a_status(self, repo):
        for index in range(210):
            repo.put_block(
                TENANT,
                Block(
                    block_id=mint_id(BLOCK_PREFIX),
                    namespace=f"ns.{index}",
                    plane=Plane.ASSET,
                    owner_tenant_id=TENANT,
                ),
            )
        assert len(repo.list_blocks(TENANT)) == 210
        assert len(repo.list_blocks(TENANT, status="active")) == 210


class TestVersionStatusesForAListing:
    def test_majors_come_from_the_owning_partition(self, repo):
        tenant_block = mint_id(BLOCK_PREFIX)
        system_block = mint_id(BLOCK_PREFIX)
        repo.put_block_version(
            TENANT, BlockVersion(block_id=tenant_block, major=1, status=VersionStatus.ACTIVE)
        )
        repo.put_block_version(
            TENANT, BlockVersion(block_id=tenant_block, major=2, status=VersionStatus.DRAFT)
        )
        repo.put_block_version(
            SYSTEM_TENANT_ID,
            BlockVersion(block_id=system_block, major=3, status=VersionStatus.DEPRECATED),
        )
        statuses = repo.list_block_version_statuses(TENANT)
        # One status per major, from its newest row; the draft is not a version.
        assert sorted(statuses[tenant_block]) == [(1, "active")]
        assert statuses[system_block] == [(3, "deprecated")]

    def test_a_major_reports_the_status_of_its_newest_row(self, repo):
        block_id = mint_id(BLOCK_PREFIX)
        repo.put_block_version(
            TENANT,
            BlockVersion(block_id=block_id, major=1, status=VersionStatus.SUPERSEDED),
        )
        repo.put_block_version(
            TENANT,
            BlockVersion(block_id=block_id, major=1, minor=1, status=VersionStatus.ACTIVE),
        )
        assert repo.list_block_version_statuses(TENANT)[block_id] == [(1, "active")]


# ---------------------------------------------------------------------------
# DELETE block — one transaction, refused once the block has published
# ---------------------------------------------------------------------------


def _stored_never_published_block(repo: RecordRepository) -> Block:
    block = _block()
    repo.claim_namespace(TENANT, block.namespace, block.block_id)
    repo.put_block(TENANT, block)
    repo.put_block_config(TENANT, block.block_id, BlockConfig(), expected_revision=0)
    return block


class TestDeleteBlock:
    def test_a_never_published_block_goes_with_its_config_and_claim(self, repo):
        block = _stored_never_published_block(repo)
        repo.delete_block(TENANT, block)
        assert repo.get_block(TENANT, block.block_id) is None
        assert repo.get_block_config(TENANT, block.block_id, consistent=True) is None
        # The namespace is free again: another block may claim it.
        repo.claim_namespace(TENANT, block.namespace, mint_id(BLOCK_PREFIX))

    def test_a_publish_that_landed_after_the_read_stops_the_delete(self, repo):
        """The route read the block as never published; a publish then moved ``publish_seq``."""
        block = _stored_never_published_block(repo)
        repo.table.update_item(
            Key={"PK": build_tenant_pk(TENANT), "SK": SK_BLOCK.format(block_id=block.block_id)},
            UpdateExpression="SET publish_seq = :one",
            ExpressionAttributeValues={":one": 1},
        )
        with pytest.raises(NotDeletableError):
            repo.delete_block(TENANT, block)
        # Nothing was removed: the block, its config and its claim all stand.
        assert repo.get_block(TENANT, block.block_id) is not None
        assert repo.get_block_config(TENANT, block.block_id, consistent=True) is not None
        with pytest.raises(BlockNamespaceCollisionError):
            repo.claim_namespace(TENANT, block.namespace, mint_id(BLOCK_PREFIX))


class TestCreateBlockWithClaim:
    """The claim, the block and an extension's first config row are one transaction."""

    def _extension(self) -> Block:
        return Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace="acme.extension",
            plane=Plane.ASSET,
            owner_tenant_id=TENANT,
        )

    def test_all_three_rows_are_written_together(self, repo):
        block = self._extension()
        repo.create_block_with_claim(TENANT, TENANT, block, applies_to=["entity.person"])
        assert repo.get_block(TENANT, block.block_id) is not None
        assert repo.get_namespace_claim(TENANT, "acme.extension") == block.block_id
        config = repo.get_block_config(TENANT, block.block_id, consistent=True)
        assert config.applies_to == ["entity.person"]

    def test_when_the_config_put_fails_no_block_and_no_claim_remain(self, repo):
        block = self._extension()
        # A config row already at this id makes the third write of the transaction fail.
        repo.put_block_config(TENANT, block.block_id, BlockConfig(applies_to=["entity.person"]))
        with pytest.raises(repo.table.meta.client.exceptions.TransactionCanceledException):
            repo.create_block_with_claim(TENANT, TENANT, block, applies_to=["entity.person"])
        assert repo.get_block(TENANT, block.block_id) is None
        assert repo.get_namespace_claim(TENANT, "acme.extension") is None

    def test_a_namespace_another_block_holds_is_a_collision_and_writes_nothing(self, repo):
        first = self._extension()
        repo.create_block_with_claim(TENANT, TENANT, first)
        second = self._extension()
        with pytest.raises(BlockNamespaceCollisionError):
            repo.create_block_with_claim(TENANT, TENANT, second, applies_to=["entity.person"])
        assert repo.get_block(TENANT, second.block_id) is None
        assert repo.get_block_config(TENANT, second.block_id, consistent=True) is None
        assert repo.get_namespace_claim(TENANT, "acme.extension") == first.block_id
