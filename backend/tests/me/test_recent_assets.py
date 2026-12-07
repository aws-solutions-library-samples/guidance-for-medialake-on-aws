"""Unit tests for the recent-assets repository operations (My Recent Assets).

Covers:
- Record + read round-trip with denormalized snapshot fields
- Dedupe: re-touching an asset updates the record in place (no duplicates)
- Ordering: newest-first by viewed_at
- Cap: exceeding MAX_RECENT_ASSETS evicts the oldest records
- Cross-tenant isolation
- Request model validation (action enum, strict extra fields)
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE_NAME = "test-me-table"


def _create_table():
    """Create the mocked DynamoDB table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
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


def _repo():
    from me.api.repository import MeRepository

    return MeRepository(table_name=TABLE_NAME)


class TestRecordAndGet:
    @mock_aws
    def test_round_trip_with_snapshot(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        record = repo.record_recent_asset(
            "t-1", "u-1", asset_id="a-1", action="viewed", name="Sunset.mp4", asset_type="video"
        )
        assert record.assetId == "a-1"
        assert record.name == "Sunset.mp4"

        items = repo.get_recent_assets("t-1", "u-1")
        assert len(items) == 1
        assert items[0].assetId == "a-1"
        assert items[0].name == "Sunset.mp4"
        assert items[0].assetType == "video"
        assert items[0].action == "viewed"

    @mock_aws
    def test_retouching_updates_in_place_no_duplicate(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()

        repo.record_recent_asset("t-1", "u-1", asset_id="a-1", action="viewed", name="Old name")
        repo.record_recent_asset("t-1", "u-1", asset_id="a-1", action="edited", name="New name")

        items = repo.get_recent_assets("t-1", "u-1")
        assert len(items) == 1
        assert items[0].action == "edited"
        assert items[0].name == "New name"
        # Exactly one physical record
        assert len(table.scan().get("Items", [])) == 1

    @mock_aws
    def test_newest_first_ordering(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()

        # Write records with explicit, distinct timestamps (direct puts so the
        # ordering doesn't depend on wall-clock granularity between calls).
        base = datetime.now(UTC)
        for i, asset_id in enumerate(["a-old", "a-mid", "a-new"]):
            table.put_item(
                Item={
                    "PK": "TENANT#t-1#USER#u-1",
                    "SK": f"RECENT#ASSET#{asset_id}",
                    "asset_id": asset_id,
                    "action": "viewed",
                    "name": asset_id,
                    "asset_type": "image",
                    "viewed_at": (base + timedelta(minutes=i)).isoformat(),
                    "entity_type": "USER_RECENT_ASSET",
                }
            )

        items = repo.get_recent_assets("t-1", "u-1")
        assert [i.assetId for i in items] == ["a-new", "a-mid", "a-old"]

    @mock_aws
    def test_limit_respected(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        for i in range(5):
            repo.record_recent_asset("t-1", "u-1", asset_id=f"a-{i}")

        assert len(repo.get_recent_assets("t-1", "u-1", limit=3)) == 3


class TestCapEviction:
    @mock_aws
    def test_cap_evicts_oldest(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()

        # Pre-seed exactly MAX records with increasing timestamps.
        base = datetime.now(UTC) - timedelta(days=1)
        for i in range(repo.MAX_RECENT_ASSETS):
            table.put_item(
                Item={
                    "PK": "TENANT#t-1#USER#u-1",
                    "SK": f"RECENT#ASSET#seed-{i:03d}",
                    "asset_id": f"seed-{i:03d}",
                    "action": "viewed",
                    "name": "",
                    "asset_type": "",
                    "viewed_at": (base + timedelta(seconds=i)).isoformat(),
                    "entity_type": "USER_RECENT_ASSET",
                }
            )

        # Recording one more evicts the oldest (seed-000).
        repo.record_recent_asset("t-1", "u-1", asset_id="a-newest")

        items = repo.get_recent_assets("t-1", "u-1", limit=repo.MAX_RECENT_ASSETS)
        asset_ids = {i.assetId for i in items}
        assert len(items) == repo.MAX_RECENT_ASSETS
        assert "a-newest" in asset_ids
        assert "seed-000" not in asset_ids
        assert "seed-001" in asset_ids


class TestTenantIsolation:
    @mock_aws
    def test_recent_assets_isolated_per_tenant(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.record_recent_asset("t-1", "u-1", asset_id="a-t1")
        repo.record_recent_asset("t-2", "u-1", asset_id="a-t2")

        t1 = repo.get_recent_assets("t-1", "u-1")
        t2 = repo.get_recent_assets("t-2", "u-1")
        assert [i.assetId for i in t1] == ["a-t1"]
        assert [i.assetId for i in t2] == ["a-t2"]

    @mock_aws
    def test_recent_assets_isolated_per_user(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.record_recent_asset("t-1", "u-1", asset_id="a-u1")
        repo.record_recent_asset("t-1", "u-2", asset_id="a-u2")

        assert [i.assetId for i in repo.get_recent_assets("t-1", "u-1")] == ["a-u1"]
        assert [i.assetId for i in repo.get_recent_assets("t-1", "u-2")] == ["a-u2"]


class TestRequestModel:
    def test_action_enum_enforced(self):
        from me.api.models import RecordRecentAssetRequest

        assert RecordRecentAssetRequest(assetId="a-1", action="Viewed ").action == "viewed"
        assert RecordRecentAssetRequest(assetId="a-1", action="edited").action == "edited"
        with pytest.raises(ValueError):
            RecordRecentAssetRequest(assetId="a-1", action="deleted")

    def test_extra_fields_rejected(self):
        from me.api.models import RecordRecentAssetRequest

        with pytest.raises(ValueError):
            RecordRecentAssetRequest(assetId="a-1", thumbnailUrl="https://example.com/x.png")

    def test_asset_id_required(self):
        from me.api.models import RecordRecentAssetRequest

        with pytest.raises(ValueError):
            RecordRecentAssetRequest(action="viewed")


class TestRemoveAndClear:
    @mock_aws
    def test_remove_single_record(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.record_recent_asset("t-1", "u-1", asset_id="a-1")
        repo.record_recent_asset("t-1", "u-1", asset_id="a-2")

        assert repo.remove_recent_asset("t-1", "u-1", "a-1") is True
        assert [i.assetId for i in repo.get_recent_assets("t-1", "u-1")] == ["a-2"]

    @mock_aws
    def test_remove_missing_record_is_false(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        assert repo.remove_recent_asset("t-1", "u-1", "does-not-exist") is False

    @mock_aws
    def test_clear_removes_all_and_only_own_records(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()

        for i in range(3):
            repo.record_recent_asset("t-1", "u-1", asset_id=f"a-{i}")
        repo.record_recent_asset("t-1", "u-2", asset_id="other-user")
        repo.record_recent_asset("t-2", "u-1", asset_id="other-tenant")
        # A non-recent record on the same PK must survive the clear.
        table.put_item(
            Item={"PK": "TENANT#t-1#USER#u-1", "SK": "PROFILE", "entity_type": "USER_PROFILE"}
        )

        assert repo.clear_recent_assets("t-1", "u-1") == 3
        assert repo.get_recent_assets("t-1", "u-1") == []
        # Other tenant/user untouched
        assert [i.assetId for i in repo.get_recent_assets("t-1", "u-2")] == ["other-user"]
        assert [i.assetId for i in repo.get_recent_assets("t-2", "u-1")] == ["other-tenant"]
        # Profile record survives
        keys = {i["SK"] for i in table.scan()["Items"]}
        assert "PROFILE" in keys

    @mock_aws
    def test_clear_empty_history_returns_zero(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        assert repo.clear_recent_assets("t-1", "u-1") == 0


class TestSnapshotPreservation:
    @mock_aws
    def test_edited_touch_without_snapshot_preserves_name_and_type(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.record_recent_asset(
            "t-1", "u-1", asset_id="a-1", action="viewed", name="Sunset.mp4", asset_type="video"
        )
        record = repo.record_recent_asset("t-1", "u-1", asset_id="a-1", action="edited")

        assert record.action == "edited"
        assert record.name == "Sunset.mp4"
        assert record.assetType == "video"

        items = repo.get_recent_assets("t-1", "u-1")
        assert len(items) == 1
        assert items[0].name == "Sunset.mp4"
        assert items[0].assetType == "video"
        assert items[0].action == "edited"

    @mock_aws
    def test_new_snapshot_values_overwrite(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.record_recent_asset("t-1", "u-1", asset_id="a-1", name="Old.mp4", asset_type="video")
        repo.record_recent_asset("t-1", "u-1", asset_id="a-1", action="edited", name="Renamed.mp4")

        items = repo.get_recent_assets("t-1", "u-1")
        assert items[0].name == "Renamed.mp4"
        assert items[0].assetType == "video"
