"""The seeder writes 4a's block settings through 4b's version rows.

Every seeded block comes out with an ``active`` ``1.0.0``-style row at its catalog major
(minor and patch 0), a ``publish_seq`` of at least 1, and its ``applies_to`` on the config
row. Nothing it writes is a profile, mount or axis.
"""

from __future__ import annotations

from domain.catalog import SYSTEM_BLOCKS
from domain.vocabulary import VersionStatus
from infra.constants import SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository
from workers.seed_catalog.handler import seed

from tests.schema.workers.test_seed_catalog import _FakeDynamo, _FakeTable


def _seeded() -> RecordRepository:
    table = _FakeTable()
    repo = RecordRepository(table_name="t", dynamodb_resource=_FakeDynamo(table))
    seed(repo)
    return repo


def test_every_seeded_block_has_an_active_row_with_publish_seq() -> None:
    repo = _seeded()
    for catalog_block in SYSTEM_BLOCKS:
        block = repo.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
        assert block is not None, catalog_block.namespace
        assert block.publish_seq >= 1, catalog_block.namespace
        rows = repo.list_block_versions(SYSTEM_TENANT_ID, catalog_block.block_id)
        live = [r for r in rows if r.major == catalog_block.major]
        assert len(live) == 1, catalog_block.namespace
        row = live[0]
        assert (row.minor, row.patch) == (0, 0), catalog_block.namespace
        assert row.status is VersionStatus.ACTIVE, catalog_block.namespace


def test_the_seeded_settings_carry_applies_to() -> None:
    repo = _seeded()
    configs = repo.list_block_configs(SYSTEM_TENANT_ID)
    for catalog_block in SYSTEM_BLOCKS:
        if catalog_block.applies_to:
            config = configs.get(catalog_block.block_id)
            assert config is not None, catalog_block.namespace
            assert list(config.applies_to) == list(catalog_block.applies_to)


def test_no_profile_mount_or_axis_row_is_written() -> None:
    table = _FakeTable()
    repo = RecordRepository(table_name="t", dynamodb_resource=_FakeDynamo(table))
    seed(repo)
    keys = " ".join(sk for (_pk, sk) in table.items)
    for gone in ("PROFILE#", "MOUNT#", "AXIS#"):
        assert gone not in keys
