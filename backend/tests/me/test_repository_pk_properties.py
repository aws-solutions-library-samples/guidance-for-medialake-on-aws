"""Property-based tests for Me Service tenant-scoped PK construction.

Every repository method keys per-tenant data (onboarding settings, favorites) as
``TENANT#{tenant_id}#USER#{user_id}``; settings that follow the person
(appearance, localization) are keyed ``USER#{user_id}``.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Tenant IDs: realistic tenant identifiers
tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{4,16}", fullmatch=True)

# User IDs: UUID-like strings
user_id_strategy = st.from_regex(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

TABLE_NAME = "test-me-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_dynamodb_table():
    """Create the mocked DynamoDB Users table for Me Service."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.create_table(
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
    return table


def _get_all_items(table) -> list[dict]:
    """Scan all items from the table."""
    response = table.scan()
    return response.get("Items", [])


def _get_repository(table_name: str):
    """Import and instantiate MeRepository."""
    from me.api.repository import MeRepository

    return MeRepository(table_name=table_name)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTenantScopedPKConstruction:
    """Tenant-Scoped PK Construction (Me Service).

    Every repository method keys per-tenant data (onboarding settings, favorites)
    as ``TENANT#{tenant_id}#USER#{user_id}``; settings that follow the person
    (appearance, localization) are keyed ``USER#{user_id}``.

    """

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_get_settings_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        get_settings constructs PK as TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        # Seed a settings record
        table.put_item(
            Item={
                "PK": expected_pk,
                "SK": "SETTINGS",
                "user_id": user_id,
                "onboarding": {"welcomeSeenAt": "2026-01-01T00:00:00Z"},
            }
        )

        repo = _get_repository(TABLE_NAME)
        result = repo.get_settings(tenant_id, user_id)

        # get_settings returns merged settings (not raw item), so verify
        # it found the stored record by checking the stored appearance value
        assert result["onboarding"]["welcomeSeenAt"] == "2026-01-01T00:00:00Z"

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_save_settings_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        update_settings writes PK as TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _get_repository(TABLE_NAME)
        repo.update_settings(tenant_id, user_id, {"onboarding": {"promptsDisabled": True}})

        items = _get_all_items(table)
        settings_items = [i for i in items if i["SK"] == "SETTINGS"]
        assert len(settings_items) == 1
        assert settings_items[0]["PK"] == expected_pk

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_update_settings_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        update_settings (with existing data) writes PK as
        TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        # Seed existing settings
        table.put_item(
            Item={
                "PK": expected_pk,
                "SK": "SETTINGS",
                "user_id": user_id,
                "onboarding": {"welcomeSeenAt": "2026-01-01T00:00:00Z"},
            }
        )

        repo = _get_repository(TABLE_NAME)
        repo.update_settings(tenant_id, user_id, {"onboarding": {"promptsDisabled": True}})

        items = _get_all_items(table)
        settings_items = [i for i in items if i["SK"] == "SETTINGS"]
        assert len(settings_items) == 1
        assert settings_items[0]["PK"] == expected_pk
        assert settings_items[0]["onboarding"]["promptsDisabled"] is True

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_get_favorites_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        get_favorites queries using PK TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        # Seed a favorite record at the correct PK
        table.put_item(
            Item={
                "PK": expected_pk,
                "SK": "FAV#asset#9999999999999",
                "favorite_id": "fav-001",
                "item_id": "item-001",
                "item_type": "asset",
                "added_at": "2024-01-01T00:00:00+00:00",
            }
        )

        repo = _get_repository(TABLE_NAME)
        favorites, _ = repo.get_favorites(tenant_id, user_id)

        assert len(favorites) == 1
        assert favorites[0].itemId == "item-001"

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_add_favorite_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        add_favorite writes PK as TENANT#{tenant_id}#USER#{user_id}.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _get_repository(TABLE_NAME)
        repo.add_favorite(tenant_id, user_id, item_id="item-001", item_type="asset")

        items = _get_all_items(table)
        fav_items = [i for i in items if i["SK"].startswith("FAV#")]
        assert len(fav_items) == 1
        assert fav_items[0]["PK"] == expected_pk

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_remove_favorite_uses_tenant_scoped_pk(self, tenant_id: str, user_id: str):
        """

        remove_favorite uses PK TENANT#{tenant_id}#USER#{user_id} to find
        and delete the favorite.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        expected_pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _get_repository(TABLE_NAME)
        repo.add_favorite(tenant_id, user_id, item_id="item-001", item_type="asset")
        assert {i["PK"] for i in _get_all_items(table)} == {expected_pk}

        result = repo.remove_favorite(tenant_id, user_id, item_id="item-001", item_type="asset")

        assert result is True
        # Both the favorite and its lookup marker were deleted.
        assert _get_all_items(table) == []

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_personal_settings_use_the_user_key_in_every_tenant(self, tenant_id: str, user_id: str):
        """Appearance and localization follow the person: one item, PK=USER#{user_id}."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_dynamodb_table()
        repo = _get_repository(TABLE_NAME)

        repo.update_settings(tenant_id, user_id, {"appearance": {"mode": "light"}})

        settings_items = [i for i in _get_all_items(table) if i["SK"] == "SETTINGS"]
        assert [i["PK"] for i in settings_items] == [f"USER#{user_id}"]
        other = repo.get_settings(f"{tenant_id}-other", user_id)
        assert other["appearance"]["mode"] == "light"
