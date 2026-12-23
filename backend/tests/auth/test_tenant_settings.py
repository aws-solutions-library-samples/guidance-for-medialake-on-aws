"""``collections.tenant_wide_grants_enabled``: where it is stored, its default and its failures.

The reader runs against moto's DynamoDB with the tenant config row shape the Tenants service
writes (``PK=TENANT#{t}``, ``SK=CONFIG``, a ``settings`` map).
"""

from __future__ import annotations

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from shared_utilities import tenant_settings as ts

TABLE = "test-config"
TENANT = "tnt-1"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def config():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table = resource.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        yield resource, table


def _tenant(table, flags=None, tenant: str = TENANT) -> None:
    item = {"PK": f"TENANT#{tenant}", "SK": "CONFIG", "status": "active"}
    if flags is not None:
        item["settings"] = flags
    table.put_item(Item=item)


def _reader(resource, clock=None) -> ts.TenantSettingsReader:
    return ts.TenantSettingsReader(resource, TABLE, clock=clock or Clock())


class TestValue:
    def test_the_setting_is_named_for_its_domain(self):
        assert ts.TENANT_WIDE_GRANTS_SETTING == "collections.tenant_wide_grants_enabled"

    def test_a_tenant_without_a_stored_value_gets_the_default_on(self, config):
        resource, table = config
        _tenant(table, {"api_keys_enabled": True})
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is True

    def test_a_tenant_without_settings_gets_the_default_on(self, config):
        resource, table = config
        _tenant(table)
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is True

    def test_a_row_holding_only_the_old_feature_flags_map_reads_as_the_default(self, config):
        resource, table = config
        table.put_item(
            Item={
                "PK": f"TENANT#{TENANT}",
                "SK": "CONFIG",
                "feature_flags": {"collections_tenant_wide_grants_enabled": False},
            }
        )
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is True

    def test_a_tenant_with_no_config_row_gets_the_default_on(self, config):
        resource, _ = config
        assert _reader(resource).tenant_wide_grants_enabled("nobody") is True

    @pytest.mark.parametrize("stored", [True, False])
    def test_the_stored_value_wins(self, config, stored):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": stored})
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is stored

    def test_it_reads_the_tenants_own_row_only(self, config):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": False}, tenant="other")
        _tenant(table, {"collections_tenant_wide_grants_enabled": True})
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is True


class TestFailures:
    def test_a_read_error_takes_the_safe_value_off(self, config):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": True})

        class Broken:
            def Table(self, _name):  # noqa: N802 - boto3's name
                raise ClientError({"Error": {"Code": "ThrottlingException"}}, "GetItem")

        assert _reader(Broken()).tenant_wide_grants_enabled(TENANT) is False

    def test_a_stored_value_that_is_not_a_boolean_takes_the_safe_value_off(self, config):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": "yes"})
        assert _reader(resource).tenant_wide_grants_enabled(TENANT) is False

    def test_an_unconfigured_table_or_empty_tenant_is_off(self, config):
        resource, _ = config
        assert ts.TenantSettingsReader(resource, "").tenant_wide_grants_enabled(TENANT) is False
        assert _reader(resource).tenant_wide_grants_enabled("") is False


class TestCache:
    def test_an_answer_is_kept_for_sixty_seconds(self, config):
        resource, table = config
        clock = Clock()
        reader = _reader(resource, clock)
        _tenant(table, {"collections_tenant_wide_grants_enabled": True})
        assert reader.tenant_wide_grants_enabled(TENANT) is True

        _tenant(table, {"collections_tenant_wide_grants_enabled": False})
        clock.now += ts.CACHE_TTL_SECONDS - 1
        assert reader.tenant_wide_grants_enabled(TENANT) is True  # still cached
        clock.now += 2
        assert reader.tenant_wide_grants_enabled(TENANT) is False  # re-read

    def test_the_ttl_is_sixty_seconds(self):
        assert ts.CACHE_TTL_SECONDS == 60

    def test_a_failure_is_cached_only_briefly_and_then_recovers(self, config):
        resource, table = config
        clock = Clock()
        calls = {"n": 0}

        class Flaky:
            def Table(self, name):  # noqa: N802 - boto3's name
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem")
                return resource.Table(name)

        reader = ts.TenantSettingsReader(Flaky(), TABLE, clock=clock)
        _tenant(table, {"collections_tenant_wide_grants_enabled": True})
        assert reader.tenant_wide_grants_enabled(TENANT) is False
        assert reader.tenant_wide_grants_enabled(TENANT) is False  # no second call yet
        assert calls["n"] == 1
        clock.now += ts.ERROR_TTL_SECONDS + 1
        assert reader.tenant_wide_grants_enabled(TENANT) is True

    def test_tenants_are_cached_separately(self, config):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": False}, tenant="a")
        _tenant(table, {"collections_tenant_wide_grants_enabled": True}, tenant="b")
        reader = _reader(resource)
        assert reader.tenant_wide_grants_enabled("a") is False
        assert reader.tenant_wide_grants_enabled("b") is True


class _CountingResource:
    """Wraps a resource and counts ``get_item`` calls."""

    def __init__(self, resource) -> None:
        self._resource = resource
        self.get_item_calls = 0

    def Table(self, name):  # noqa: N802 - boto3's name
        table = self._resource.Table(name)
        outer = self

        class _Table:
            def get_item(self, **kwargs):
                outer.get_item_calls += 1
                return table.get_item(**kwargs)

        return _Table()


class TestApiKeysEnabled:
    """``api_keys_enabled``: the same reader, the same cache, a second setting."""

    def test_the_setting_is_named_for_its_attribute(self):
        assert ts.API_KEYS_SETTING == "api_keys_enabled"
        assert ts.API_KEYS_DEFAULT is True

    def test_a_tenant_without_a_stored_value_gets_the_default_on(self, config):
        resource, table = config
        _tenant(table, {"collections_tenant_wide_grants_enabled": False})
        assert _reader(resource).api_keys_enabled(TENANT) is True

    def test_a_tenant_without_settings_or_a_row_gets_the_default_on(self, config):
        resource, table = config
        _tenant(table)
        assert _reader(resource).api_keys_enabled(TENANT) is True
        assert _reader(resource).api_keys_enabled("nobody") is True

    @pytest.mark.parametrize("stored", [True, False])
    def test_the_stored_value_wins(self, config, stored):
        resource, table = config
        _tenant(table, {"api_keys_enabled": stored})
        assert _reader(resource).api_keys_enabled(TENANT) is stored

    @pytest.mark.parametrize("stored", ["yes", "false", 0, 1, ["x"]])
    def test_a_stored_value_that_is_not_a_boolean_takes_the_safe_value_off(self, config, stored):
        resource, table = config
        _tenant(table, {"api_keys_enabled": stored})
        assert _reader(resource).api_keys_enabled(TENANT) is False

    def test_a_read_error_takes_the_safe_value_off(self):
        class Broken:
            def Table(self, _name):  # noqa: N802 - boto3's name
                raise ClientError({"Error": {"Code": "ThrottlingException"}}, "GetItem")

        assert _reader(Broken()).api_keys_enabled(TENANT) is False

    def test_an_unconfigured_table_or_empty_tenant_is_off(self, config):
        resource, _ = config
        assert ts.TenantSettingsReader(resource, "").api_keys_enabled(TENANT) is False
        assert _reader(resource).api_keys_enabled("") is False

    def test_a_row_holding_only_the_old_feature_flags_map_reads_as_the_default_on(self, config):
        resource, table = config
        table.put_item(
            Item={
                "PK": f"TENANT#{TENANT}",
                "SK": "CONFIG",
                "feature_flags": {"api_keys": False},
            }
        )
        assert _reader(resource).api_keys_enabled(TENANT) is True

    def test_it_reads_the_tenants_own_row_only(self, config):
        resource, table = config
        _tenant(table, {"api_keys_enabled": False}, tenant="other")
        _tenant(table, {"api_keys_enabled": True})
        assert _reader(resource).api_keys_enabled(TENANT) is True
        assert _reader(resource).api_keys_enabled("other") is False

    def test_one_read_serves_both_settings(self, config):
        resource, table = config
        _tenant(
            table,
            {"api_keys_enabled": False, "collections_tenant_wide_grants_enabled": False},
        )
        counting = _CountingResource(resource)
        reader = ts.TenantSettingsReader(counting, TABLE, clock=Clock())
        assert reader.api_keys_enabled(TENANT) is False
        assert reader.tenant_wide_grants_enabled(TENANT) is False
        assert counting.get_item_calls == 1

    def test_one_read_serves_both_settings_in_the_other_order(self, config):
        resource, table = config
        _tenant(table, {"api_keys_enabled": True})
        counting = _CountingResource(resource)
        reader = ts.TenantSettingsReader(counting, TABLE, clock=Clock())
        assert reader.tenant_wide_grants_enabled(TENANT) is True
        assert reader.api_keys_enabled(TENANT) is True
        assert counting.get_item_calls == 1

    def test_the_two_settings_do_not_mask_each_other(self, config):
        resource, table = config
        _tenant(table, {"api_keys_enabled": False, "collections_tenant_wide_grants_enabled": True})
        reader = _reader(resource)
        assert reader.api_keys_enabled(TENANT) is False
        assert reader.tenant_wide_grants_enabled(TENANT) is True

    def test_a_switch_off_is_seen_after_the_sixty_second_cache_and_not_before(self, config):
        resource, table = config
        clock = Clock()
        reader = _reader(resource, clock)
        _tenant(table, {"api_keys_enabled": True})
        assert reader.api_keys_enabled(TENANT) is True

        _tenant(table, {"api_keys_enabled": False})
        clock.now += ts.CACHE_TTL_SECONDS - 1
        assert reader.api_keys_enabled(TENANT) is True  # still cached: the bound on a switch-off
        clock.now += 2
        assert reader.api_keys_enabled(TENANT) is False

    def test_a_failure_is_cached_only_briefly_and_then_recovers(self, config):
        resource, table = config
        clock = Clock()
        calls = {"n": 0}

        class Flaky:
            def Table(self, name):  # noqa: N802 - boto3's name
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem")
                return resource.Table(name)

        reader = ts.TenantSettingsReader(Flaky(), TABLE, clock=clock)
        _tenant(table, {"api_keys_enabled": True})
        assert reader.api_keys_enabled(TENANT) is False
        assert reader.api_keys_enabled(TENANT) is False  # no second call yet
        assert calls["n"] == 1
        clock.now += ts.ERROR_TTL_SECONDS + 1
        assert reader.api_keys_enabled(TENANT) is True

    def test_a_bad_value_is_cached_only_briefly_and_then_recovers(self, config):
        resource, table = config
        clock = Clock()
        reader = _reader(resource, clock)
        _tenant(table, {"api_keys_enabled": "oops"})
        assert reader.api_keys_enabled(TENANT) is False
        _tenant(table, {"api_keys_enabled": True})
        clock.now += ts.ERROR_TTL_SECONDS + 1
        assert reader.api_keys_enabled(TENANT) is True

    def test_a_bad_value_for_one_setting_does_not_turn_the_other_off(self, config):
        resource, table = config
        _tenant(table, {"api_keys_enabled": "oops", "collections_tenant_wide_grants_enabled": True})
        reader = _reader(resource)
        assert reader.api_keys_enabled(TENANT) is False
        assert reader.tenant_wide_grants_enabled(TENANT) is True

    def test_the_two_copies_of_the_file_are_identical(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        layer = root / "layers/shared-utilities/python/shared_utilities/tenant_settings.py"
        copy = root / "backend/src/auth/custom_authorizer/tenant_settings.py"
        assert layer.read_bytes() == copy.read_bytes()
