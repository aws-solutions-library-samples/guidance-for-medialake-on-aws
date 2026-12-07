"""Block-version writes are conditional; a race cannot overwrite a major.

``put_block_version`` was an unconditional ``put_item``: two concurrent creates
that both derived ``latest_major + 1`` replaced each other, two publishes of
the same draft both "won", and a publish racing an in-place draft edit lost one
write with no error — including overwriting an immutable published major. The
write is now conditioned on ``attribute_not_exists(SK)`` (create) or on the
status the caller read (lifecycle), and ``latest_major`` only ever advances.
"""

from __future__ import annotations

import boto3
import pytest
from domain.errors import BlockVersionWriteConflictError
from domain.records import BlockVersion
from domain.vocabulary import VersionStatus
from infra.record_repository import RecordRepository
from moto import mock_aws

from .test_record_repository import TABLE_NAME, TENANT, _block, _create_table


@pytest.fixture
def repo():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        yield RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb)


def _draft(block_id: str, major: int) -> BlockVersion:
    return BlockVersion(block_id=block_id, major=major, status=VersionStatus.DRAFT)


class TestCreateIsWriteOnce:
    def test_second_create_of_the_same_major_loses(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        first = _draft(block.block_id, 1)
        repo.put_block_version(TENANT, first, expect_new=True)

        with pytest.raises(BlockVersionWriteConflictError) as exc:
            repo.put_block_version(TENANT, _draft(block.block_id, 1), expect_new=True)

        assert exc.value.status_code == 409
        assert exc.value.error_code == "SCHEMA-063"
        # The first draft is intact — nothing was replaced.
        assert repo.get_block_version(TENANT, block.block_id, 1).created_at == first.created_at

    def test_published_major_cannot_be_replaced_by_a_create(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        published = BlockVersion(
            block_id=block.block_id, major=1, status=VersionStatus.ACTIVE, content_hash="h1"
        )
        repo.put_block_version(TENANT, published, expect_new=True)

        with pytest.raises(BlockVersionWriteConflictError):
            repo.put_block_version(TENANT, _draft(block.block_id, 1), expect_new=True)

        stored = repo.get_block_version(TENANT, block.block_id, 1)
        assert stored.status is VersionStatus.ACTIVE
        assert stored.content_hash == "h1"


class TestLifecycleTransitionsAreConditional:
    def test_second_publish_of_the_same_draft_loses(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        repo.put_block_version(TENANT, _draft(block.block_id, 1), expect_new=True)

        winner = BlockVersion(
            block_id=block.block_id, major=1, status=VersionStatus.ACTIVE, content_hash="w"
        )
        repo.put_block_version(TENANT, winner, expected_status="draft")

        loser = BlockVersion(
            block_id=block.block_id, major=1, status=VersionStatus.ACTIVE, content_hash="l"
        )
        with pytest.raises(BlockVersionWriteConflictError):
            repo.put_block_version(TENANT, loser, expected_status="draft")

        assert repo.get_block_version(TENANT, block.block_id, 1).content_hash == "w"

    def test_draft_edit_racing_a_publish_cannot_regress_it(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        repo.put_block_version(TENANT, _draft(block.block_id, 1), expect_new=True)
        repo.put_block_version(
            TENANT,
            BlockVersion(block_id=block.block_id, major=1, status=VersionStatus.ACTIVE),
            expected_status="draft",
        )

        # An editor that read the DRAFT and now saves it must not turn the
        # published major back into a draft.
        with pytest.raises(BlockVersionWriteConflictError):
            repo.put_block_version(TENANT, _draft(block.block_id, 1), expected_status="draft")

        assert repo.get_block_version(TENANT, block.block_id, 1).status is VersionStatus.ACTIVE

    def test_unconditional_put_is_still_available(self, repo) -> None:
        block = _block()
        repo.put_block_version(TENANT, _draft(block.block_id, 1))
        repo.put_block_version(TENANT, _draft(block.block_id, 1))  # no condition → fine

    def test_expect_new_and_expected_status_are_exclusive(self, repo) -> None:
        with pytest.raises(ValueError):
            repo.put_block_version(TENANT, _draft("blk_x", 1), expect_new=True, expected_status="d")


class TestLatestMajorOnlyAdvances:
    def test_lower_major_cannot_regress_the_counter(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)

        repo.advance_latest_major(TENANT, block.block_id, 3)
        repo.advance_latest_major(TENANT, block.block_id, 2)  # the slower publish of a lower major

        assert repo.get_block(TENANT, block.block_id).latest_major == 3

    def test_advances_from_zero_and_upward(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        repo.advance_latest_major(TENANT, block.block_id, 1)
        repo.advance_latest_major(TENANT, block.block_id, 2)
        assert repo.get_block(TENANT, block.block_id).latest_major == 2
