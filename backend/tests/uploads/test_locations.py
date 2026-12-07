"""Tests for upload location memory (recents top-3 + favorites)."""

from __future__ import annotations

import os

import boto3
import pytest
from moto import mock_aws

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

TABLE = "test-upload-aliases"
TENANT = "t-1"
USER = "u-1"


@pytest.fixture
def locations_mod():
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
        import importlib

        import uploads.locations as mod

        importlib.reload(mod)
        yield mod


def _rec(mod, target_id, folder=""):
    mod.record_recent(
        TABLE,
        tenant_id=TENANT,
        user_id=USER,
        target_type="connector",
        target_id=target_id,
        folder=folder,
    )


class TestRecents:
    def test_most_recent_first_capped_at_three(self, locations_mod):
        mod = locations_mod
        for cid in ("c-1", "c-2", "c-3", "c-4"):
            _rec(mod, cid)
        recent = mod.list_recent(TABLE, tenant_id=TENANT, user_id=USER)
        assert [r["targetId"] for r in recent] == ["c-4", "c-3", "c-2"]

    def test_reuse_moves_to_front_without_duplicate(self, locations_mod):
        mod = locations_mod
        for cid in ("c-1", "c-2", "c-1"):
            _rec(mod, cid)
        recent = mod.list_recent(TABLE, tenant_id=TENANT, user_id=USER)
        assert [r["targetId"] for r in recent] == ["c-1", "c-2"]

    def test_same_target_different_folder_is_distinct(self, locations_mod):
        mod = locations_mod
        _rec(mod, "c-1", "a/")
        _rec(mod, "c-1", "b/")
        recent = mod.list_recent(TABLE, tenant_id=TENANT, user_id=USER)
        assert [(r["targetId"], r["folder"]) for r in recent] == [("c-1", "b/"), ("c-1", "a/")]

    def test_other_user_sees_nothing(self, locations_mod):
        mod = locations_mod
        _rec(mod, "c-1")
        assert mod.list_recent(TABLE, tenant_id=TENANT, user_id="someone-else") == []


class TestFavorites:
    def test_add_list_remove_roundtrip(self, locations_mod):
        mod = locations_mod
        mod.add_favorite(
            TABLE,
            tenant_id=TENANT,
            user_id=USER,
            target_type="alias",
            target_id="a-1",
            folder="drops/",
            display_name="Poster drops",
        )
        favs = mod.list_favorites(TABLE, tenant_id=TENANT, user_id=USER)
        assert favs == [
            {
                "targetType": "alias",
                "targetId": "a-1",
                "folder": "drops/",
                "displayName": "Poster drops",
            }
        ]
        mod.remove_favorite(
            TABLE,
            tenant_id=TENANT,
            user_id=USER,
            target_type="alias",
            target_id="a-1",
            folder="drops/",
        )
        assert mod.list_favorites(TABLE, tenant_id=TENANT, user_id=USER) == []

    def test_favorite_is_idempotent(self, locations_mod):
        mod = locations_mod
        for _ in range(2):
            mod.add_favorite(
                TABLE,
                tenant_id=TENANT,
                user_id=USER,
                target_type="connector",
                target_id="c-1",
            )
        assert len(mod.list_favorites(TABLE, tenant_id=TENANT, user_id=USER)) == 1
