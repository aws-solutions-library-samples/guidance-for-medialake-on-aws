"""Block-version writes are conditional; a race cannot overwrite a published row.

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


def _row(block_id: str, major: int, minor: int = 0, patch: int = 0, **extra) -> BlockVersion:
    return BlockVersion(
        block_id=block_id,
        major=major,
        minor=minor,
        patch=patch,
        status=VersionStatus.ACTIVE,
        **extra,
    )


class TestCreateIsWriteOnce:
    @pytest.mark.parametrize("number", [(1, 0, 0), (1, 1, 0), (1, 1, 3)])
    def test_second_create_of_the_same_row_loses(self, repo, number) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        first = _row(block.block_id, *number, content_hash="h1")
        repo.put_block_version(TENANT, first, expect_new=True)

        with pytest.raises(BlockVersionWriteConflictError) as exc:
            repo.put_block_version(
                TENANT, _row(block.block_id, *number, content_hash="h2"), expect_new=True
            )

        assert exc.value.status_code == 409
        assert exc.value.error_code == "SCHEMA-063"
        assert repo.get_block_version(TENANT, block.block_id, *number).content_hash == "h1"

    def test_a_draft_never_shares_a_key_with_a_published_row(self, repo) -> None:
        """The draft has its own row, so no draft write can reach a published one."""
        block = _block()
        repo.create_block(TENANT, block)
        repo.put_block_version(TENANT, _row(block.block_id, 1, content_hash="h1"), expect_new=True)
        repo.put_draft(TENANT, _draft(block.block_id, 1), expect_new=True)

        stored = repo.get_block_version(TENANT, block.block_id, 1)
        assert stored.status is VersionStatus.ACTIVE
        assert stored.content_hash == "h1"
        assert [v.status for v in repo.list_block_versions(TENANT, block.block_id)] == [
            VersionStatus.ACTIVE
        ]


class TestLifecycleTransitionsAreConditional:
    def test_second_publish_of_the_same_version_loses(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        repo.put_draft(TENANT, _draft(block.block_id, 0), expect_new=True)
        repo.publish_version(
            TENANT, block, _row(block.block_id, 1, content_hash="w"), supersedes=None, publish_seq=1
        )
        repo.put_draft(TENANT, _draft(block.block_id, 0), expect_new=True)
        with pytest.raises(BlockVersionWriteConflictError):
            repo.publish_version(
                TENANT,
                block,
                _row(block.block_id, 1, content_hash="l"),
                supersedes=None,
                publish_seq=1,
            )

        assert repo.get_block_version(TENANT, block.block_id, 1).content_hash == "w"
        # The loser's transaction left its draft in place.
        assert repo.get_draft(TENANT, block.block_id) is not None

    def test_a_stale_status_write_cannot_regress_a_row(self, repo) -> None:
        block = _block()
        repo.create_block(TENANT, block)
        repo.put_block_version(TENANT, _row(block.block_id, 1, content_hash="h"), expect_new=True)
        repo.put_block_version(
            TENANT,
            _row(block.block_id, 1, content_hash="h").model_copy(
                update={"status": VersionStatus.DEPRECATED}
            ),
            expected_status="active",
        )
        # A request that read the row while it was active must not write it back.
        with pytest.raises(BlockVersionWriteConflictError):
            repo.put_block_version(
                TENANT, _row(block.block_id, 1, content_hash="h"), expected_status="active"
            )

        assert repo.get_block_version(TENANT, block.block_id, 1).status is VersionStatus.DEPRECATED

    def test_unconditional_put_is_still_available(self, repo) -> None:
        block = _block()
        repo.put_block_version(TENANT, _row(block.block_id, 1))
        repo.put_block_version(TENANT, _row(block.block_id, 1))  # no condition → fine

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
