"""The saved-match table: versions, idempotency, tenant isolation and the per-tenant limit."""

from __future__ import annotations

import boto3
import pytest
from domain.saved_match import (
    SavedMatchLimitExceeded,
    SavedMatchRecord,
    SavedMatchVersionConflict,
)
from infra import saved_match_store as store
from moto import mock_aws

_T = "tnt_0000000000000001"
_OTHER = "tnt_0000000000000002"
_NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv(store.TABLE_ENV_VAR, "saved-matches-test")
        monkeypatch.delenv(store.LIMIT_ENV_VAR, raising=False)
        monkeypatch.setattr(store, "_resource", None)
        monkeypatch.setattr(store, "_client", None)
        boto3.client("dynamodb").create_table(
            TableName="saved-matches-test",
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
        yield


def _rec(ref="collection:c1:rule:r1", version=1, rule="{}", tenant=_T):
    return SavedMatchRecord(tenant, ref, f"sm_{ref}_{tenant}", "asset", version, rule)


def _count(tenant=_T) -> int:
    item = store._table().get_item(Key={"PK": store.pk(tenant), "SK": store.SK_COUNT}).get("Item")
    return int(item["saved_match_count"]) if item else 0


def test_put_then_get_round_trips(table):
    assert store.put(_rec(rule='{"a":1}'), _NOW) is True
    got = store.get(_T, "collection:c1:rule:r1")
    assert got is not None and got.rule() == {"a": 1} and got.saved_match_version == 1
    assert _count() == 1


def test_the_same_version_and_rule_is_a_repeat(table):
    store.put(_rec(), _NOW)
    assert store.put(_rec(), _NOW) is False
    assert _count() == 1


def test_the_same_version_with_another_rule_conflicts(table):
    store.put(_rec(rule='{"a":1}'), _NOW)
    with pytest.raises(SavedMatchVersionConflict) as raised:
        store.put(_rec(rule='{"a":2}'), _NOW)
    assert raised.value.details == {"storedVersion": 1}


def test_an_older_version_conflicts(table):
    store.put(_rec(version=3), _NOW)
    with pytest.raises(SavedMatchVersionConflict):
        store.put(_rec(version=2), _NOW)
    assert store.get(_T, "collection:c1:rule:r1").saved_match_version == 3


def test_a_newer_version_replaces_without_taking_another_slot(table):
    store.put(_rec(version=1, rule='{"a":1}'), _NOW)
    assert store.put(_rec(version=2, rule='{"a":2}'), _NOW) is True
    assert store.get(_T, "collection:c1:rule:r1").rule() == {"a": 2}
    assert _count() == 1


def test_the_limit_rejects_beyond_it_with_a_typed_error(table):
    store.put(_rec("collection:c1:rule:r1"), _NOW, limit=2)
    store.put(_rec("collection:c1:rule:r2"), _NOW, limit=2)
    with pytest.raises(SavedMatchLimitExceeded) as raised:
        store.put(_rec("collection:c1:rule:r3"), _NOW, limit=2)
    assert raised.value.error_code == "SAVED_MATCH_LIMIT_EXCEEDED"
    assert raised.value.status_code == 409 and raised.value.details == {"limit": 2}
    assert store.get(_T, "collection:c1:rule:r3") is None
    assert _count() == 2


def test_updating_and_repeating_at_the_limit_still_work(table):
    store.put(_rec("collection:c1:rule:r1"), _NOW, limit=1)
    assert store.put(_rec("collection:c1:rule:r1"), _NOW, limit=1) is False
    assert store.put(_rec("collection:c1:rule:r1", version=2), _NOW, limit=1) is True


def test_a_delete_frees_a_slot(table):
    store.put(_rec("collection:c1:rule:r1"), _NOW, limit=1)
    assert store.delete(_T, "collection:c1:rule:r1") is not None
    assert _count() == 0
    store.put(_rec("collection:c1:rule:r2"), _NOW, limit=1)


def test_deleting_what_is_not_there_is_none(table):
    assert store.delete(_T, "collection:c1:rule:r1") is None


def test_the_limit_is_per_tenant(table):
    store.put(_rec(tenant=_T), _NOW, limit=1)
    store.put(_rec(tenant=_OTHER), _NOW, limit=1)
    assert store.get(_OTHER, "collection:c1:rule:r1").tenant_id == _OTHER
    assert [r.tenant_id for r in store.list_for_tenant(_T)] == [_T]


def test_the_limit_defaults_to_500_and_reads_the_setting(table, monkeypatch):
    assert store.tenant_limit() == 500
    monkeypatch.setenv(store.LIMIT_ENV_VAR, "7")
    assert store.tenant_limit() == 7
    monkeypatch.setenv(store.LIMIT_ENV_VAR, "bogus")
    assert store.tenant_limit() == 500
    monkeypatch.setenv(store.LIMIT_ENV_VAR, "0")
    assert store.tenant_limit() == 500


def test_list_returns_rules_not_the_count_row(table):
    store.put(_rec("collection:c1:rule:r1"), _NOW)
    store.put(_rec("collection:c1:rule:r2"), _NOW)
    assert sorted(r.owner_ref for r in store.list_for_tenant(_T)) == [
        "collection:c1:rule:r1",
        "collection:c1:rule:r2",
    ]


def test_a_stream_image_decodes_to_a_record():
    image = {
        "tenant_id": {"S": _T},
        "owner_ref": {"S": "collection:c1:rule:r1"},
        "saved_match_id": {"S": "sm_x"},
        "target": {"S": "entity"},
        "saved_match_version": {"N": "4"},
        "rule_json": {"S": "{}"},
    }
    record = store.to_record(store.from_stream_image(image))
    assert (record.target, record.saved_match_version) == ("entity", 4)


class TestPerTenantLimit:
    """The tenant's own limit (T1.8): a settings row read in addition to the deployment default."""

    def test_a_tenant_without_a_row_gets_the_deployment_default(self, table, monkeypatch):
        monkeypatch.setenv(store.LIMIT_ENV_VAR, "7")
        assert store.tenant_limit(_T) == 7

    def test_a_tenants_row_overrides_the_default_for_that_tenant_only(self, table, monkeypatch):
        monkeypatch.setenv(store.LIMIT_ENV_VAR, "7")
        store.set_tenant_limit(_T, 2)
        assert store.tenant_limit(_T) == 2
        assert store.tenant_limit(_OTHER) == 7

    def test_the_override_may_exceed_the_default(self, table):
        store.set_tenant_limit(_T, 5000)
        assert store.tenant_limit(_T) == 5000

    def test_clearing_the_override_returns_to_the_default(self, table):
        store.set_tenant_limit(_T, 2)
        store.set_tenant_limit(_T, None)
        assert store.tenant_limit(_T) == 500

    @pytest.mark.parametrize("bad", [0, -1, True, 1.5, "3"])
    def test_a_limit_that_is_not_a_positive_integer_is_refused(self, table, bad):
        with pytest.raises(ValueError):
            store.set_tenant_limit(_T, bad)

    def test_registration_enforces_the_tenants_override(self, table):
        store.set_tenant_limit(_T, 1)
        store.put(_rec("collection:c1:rule:r1"), _NOW)
        with pytest.raises(SavedMatchLimitExceeded) as raised:
            store.put(_rec("collection:c1:rule:r2"), _NOW)
        assert raised.value.details == {"limit": 1}
        # Another tenant still has the default.
        store.put(_rec("collection:c1:rule:r2", tenant=_OTHER), _NOW)

    def test_registration_enforces_a_raised_limit(self, table, monkeypatch):
        monkeypatch.setenv(store.LIMIT_ENV_VAR, "1")
        store.set_tenant_limit(_T, 2)
        store.put(_rec("collection:c1:rule:r1"), _NOW)
        store.put(_rec("collection:c1:rule:r2"), _NOW)
        with pytest.raises(SavedMatchLimitExceeded):
            store.put(_rec("collection:c1:rule:r3"), _NOW)

    def test_lowering_the_limit_below_what_a_tenant_holds_keeps_what_it_has(self, table):
        store.put(_rec("collection:c1:rule:r1"), _NOW)
        store.put(_rec("collection:c1:rule:r2"), _NOW)
        store.set_tenant_limit(_T, 1)
        assert store.put(_rec("collection:c1:rule:r1", version=2), _NOW) is True
        with pytest.raises(SavedMatchLimitExceeded):
            store.put(_rec("collection:c1:rule:r3"), _NOW)
        assert _count() == 2

    def test_the_settings_row_is_neither_listed_nor_a_saved_match_stream_row(self, table):
        store.set_tenant_limit(_T, 3)
        assert store.list_for_tenant(_T) == []
        assert not store.SK_SETTINGS.startswith(store.SK_PREFIX)
        assert not store.SK_COUNT.startswith(store.SK_PREFIX)

    def test_an_unreadable_value_falls_back_to_the_default(self, table):
        store._table().put_item(
            Item={"PK": store.pk(_T), "SK": store.SK_SETTINGS, "saved_match_limit": "many"}
        )
        assert store.tenant_limit(_T) == 500


class TestCount:
    def test_a_tenant_with_no_saved_matches_counts_zero(self, table):
        assert store.count(_T) == 0

    def test_it_follows_registration_and_deletion(self, table):
        store.put(_rec("collection:c1:rule:r1"), _NOW)
        store.put(_rec("collection:c1:rule:r2"), _NOW)
        assert store.count(_T) == 2
        store.delete(_T, "collection:c1:rule:r1")
        assert store.count(_T) == 1
        assert store.count(_OTHER) == 0


def test_a_failed_mark_happens_once_and_is_read_back(table):
    record = _rec()
    store.put(record, _NOW)
    assert store.mark_failed(record, "FIELD_REMOVED", ("media_format", "media_type"), _NOW) is True
    assert store.mark_failed(record, "FIELD_REMOVED", ("media_type",), _NOW) is False
    got = store.get(_T, record.owner_ref)
    assert got.failure_reason == "FIELD_REMOVED"
    assert got.failed_fields == ("media_format", "media_type")


def test_a_failed_mark_does_not_land_on_a_newer_version_and_a_new_version_clears_it(table):
    old = _rec(version=1)
    store.put(old, _NOW)
    store.put(_rec(version=2), _NOW)
    assert store.mark_failed(old, "FIELD_REMOVED", ("x",), _NOW) is False
    new = _rec(version=3)
    store.put(new, _NOW)
    store.mark_failed(new, "FIELD_REMOVED", ("x",), _NOW)
    store.put(_rec(version=4), _NOW)
    assert store.get(_T, new.owner_ref).failure_reason is None
