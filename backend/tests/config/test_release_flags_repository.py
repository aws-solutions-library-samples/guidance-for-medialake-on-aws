"""Repository tests for the ``release_flags`` map on the system settings row.

Each key is SET or REMOVEd on its own, so two admins writing different keys at the same time
both survive (the same reasoning as ``update_system_settings``). Moto backs the table.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

_config_src = str(Path(__file__).resolve().parents[2] / "src" / "config")
if _config_src in sys.path:
    sys.path.remove(_config_src)
sys.path.insert(0, _config_src)
for _mod_name in list(sys.modules):
    if _mod_name == "domain" or _mod_name.startswith("domain."):
        del sys.modules[_mod_name]

from config.api.repository import ConfigRepository  # noqa: E402

CONFIG_TABLE = "test-config-release-flags"
ROW_KEY = {"PK": "TENANT#default#SYSTEM_SETTINGS", "SK": "SETTINGS"}


def _create_config_table():
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=CONFIG_TABLE,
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


def _row():
    return (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(CONFIG_TABLE)
        .get_item(Key=ROW_KEY)
        .get("Item")
    )


class TestReadReleaseFlags:
    @mock_aws
    def test_absent_row_reads_as_empty(self):
        _create_config_table()
        assert ConfigRepository(CONFIG_TABLE).read_release_flags("default") == {}

    @mock_aws
    def test_row_without_the_map_reads_as_empty(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_system_settings("default", {"tenant_defaults": {"api_keys_enabled": True}})
        assert repo.read_release_flags("default") == {}


class TestUpdateReleaseFlags:
    @mock_aws
    def test_set_writes_the_value_and_returns_the_old_map(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        old = repo.update_release_flags("default", {"new-agents-ui": True}, actor="u-1")
        assert old == {}
        assert repo.read_release_flags("default") == {"new-agents-ui": True}

    @mock_aws
    def test_false_is_stored_as_false(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_release_flags("default", {"faster-search": False}, actor="u-1")
        assert repo.read_release_flags("default") == {"faster-search": False}

    @mock_aws
    def test_reset_removes_only_that_key(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_release_flags("default", {"a-flag": True, "b-flag": False}, actor="u-1")
        old = repo.update_release_flags("default", {"a-flag": None}, actor="u-2")
        assert old == {"a-flag": True, "b-flag": False}
        assert repo.read_release_flags("default") == {"b-flag": False}

    @mock_aws
    def test_reset_of_a_key_that_was_never_stored_is_harmless(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        assert repo.update_release_flags("default", {"a-flag": None}, actor="u-1") == {}
        assert repo.read_release_flags("default") == {}

    @mock_aws
    def test_records_updated_at_and_updated_by(self):
        _create_config_table()
        ConfigRepository(CONFIG_TABLE).update_release_flags(
            "default", {"a-flag": True}, actor="u-9"
        )
        row = _row()
        assert row["updated_by"] == "u-9"
        assert row["updated_at"]
        assert row["entity_type"] == "SYSTEM_SETTINGS"

    @mock_aws
    def test_two_admins_writing_different_keys_both_survive(self):
        """Each admin's write is a per-key update, so neither reverts the other's key."""
        _create_config_table()
        first = ConfigRepository(CONFIG_TABLE)
        second = ConfigRepository(CONFIG_TABLE)
        # Both hold a stale picture of an empty map; each writes only its own key.
        assert first.read_release_flags("default") == {}
        assert second.read_release_flags("default") == {}
        first.update_release_flags("default", {"a-flag": True}, actor="u-1")
        second.update_release_flags("default", {"b-flag": True}, actor="u-2")
        assert first.read_release_flags("default") == {"a-flag": True, "b-flag": True}

    @mock_aws
    def test_does_not_touch_the_tenant_defaults(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_system_settings("default", {"tenant_defaults": {"api_keys_enabled": False}})
        repo.update_release_flags("default", {"a-flag": True}, actor="u-1")
        assert repo.read_system_settings("default").tenant_defaults.api_keys_enabled is False
        assert _row()["release_flags"] == {"a-flag": True}

    @mock_aws
    def test_settings_update_does_not_touch_release_flags(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_release_flags("default", {"a-flag": True}, actor="u-1")
        repo.update_system_settings("default", {"tenant_defaults": {"api_keys_enabled": False}})
        assert repo.read_release_flags("default") == {"a-flag": True}
        assert repo.read_system_settings("default").tenant_defaults.api_keys_enabled is False

    @mock_aws
    def test_set_and_reset_in_one_call(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        repo.update_release_flags("default", {"a-flag": True}, actor="u-1")
        old = repo.update_release_flags("default", {"a-flag": None, "b-flag": True}, actor="u-1")
        assert old == {"a-flag": True}
        assert repo.read_release_flags("default") == {"b-flag": True}

    @mock_aws
    def test_empty_changes_write_nothing(self):
        _create_config_table()
        repo = ConfigRepository(CONFIG_TABLE)
        assert repo.update_release_flags("default", {}, actor="u-1") == {}
        assert _row() is None
