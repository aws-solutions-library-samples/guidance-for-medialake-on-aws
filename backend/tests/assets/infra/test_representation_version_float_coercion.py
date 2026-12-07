"""Version and derivative-slot rows keep the float→Decimal coercion of every asset write.

A representation registered with float technical metadata (an audio proxy's duration,
a video's frame rate) failed with ``TypeError: Float types are not supported`` on its
first version row: ``put_representation_version`` passed the row to ``put_item``
unconverted, while the representation row itself went through ``_put``/``_clean``.
Found deploying to a fresh account, where every default video pipeline failed at
``register_stem`` with a 502 from the Asset Service.
"""

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        repo = AssetRepository(TABLE)
        # A version row is written together with its representation's versions_rev
        # bump, so the representation META has to exist first.
        repo.put_representation("t1", "a1", {"representation_id": "rep-1", "version": 1})
        yield repo


def _row(**over):
    row = {
        "version_id": "v-1",
        "order_key": "0000000001",
        "technical": {"duration_seconds": 70.704, "sample_rate": 48000, "tracks": [{"fps": 25.0}]},
        "size_bytes": 1292573,
        "label": None,
    }
    row.update(over)
    return row


def test_float_technical_metadata_is_stored_as_decimal(repo):
    assert repo.put_representation_version("t1", "a1", "rep-1", _row()) is True

    stored = repo.get_representation_version("t1", "a1", "rep-1", "v-1")
    assert stored["technical"]["duration_seconds"] == Decimal("70.704")
    assert stored["technical"]["tracks"][0]["fps"] == Decimal("25.0")
    assert "label" not in stored


def test_second_write_of_the_same_version_still_reports_existing(repo):
    assert repo.put_representation_version("t1", "a1", "rep-1", _row()) is True
    assert repo.put_representation_version("t1", "a1", "rep-1", _row()) is False


def test_nested_none_values_are_dropped(repo):
    repo.put_representation_version(
        "t1", "a1", "rep-1", _row(technical={"bitrate": None, "fps": 29.97})
    )

    stored = repo.get_representation_version("t1", "a1", "rep-1", "v-1")
    assert stored["technical"] == {"fps": Decimal("29.97")}


def test_derivative_slot_with_float_technical_metadata_is_stored(repo):
    """The render slot copies the representation's technical block, floats included."""
    slot = {
        "source_version_id": "src-v1",
        "rendered_at": "2026-11-24T23:00:00Z",
        "technical": {"duration_seconds": 70.704, "fps": 25.0},
        "size_bytes": 2048,
        "components": None,
    }
    repo.put_derivative_slot("t1", "a1", "rep-proxy", slot)

    [stored] = repo.list_derivative_slots("t1", "a1", "rep-proxy")
    assert stored["technical"] == {"duration_seconds": Decimal("70.704"), "fps": Decimal("25.0")}
    assert "components" not in stored
