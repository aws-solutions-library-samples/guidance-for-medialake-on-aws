"""`live_assets.live_among`: which of the mirror's candidate assets still exist.

The contract that matters is the failure one: `None` means "unknown" and the mirror falls
back to the key layout; an empty set would mean "every asset is gone" and delete the
tenant's whole knowledge-base corpus.

"""

from __future__ import annotations

from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from workers.provision_search_provider import live_assets

TABLE = "assets-test"


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = ddb.create_table(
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
        yield t


def _core(t, tenant, asset, **extra):
    t.put_item(
        Item={
            "PK": f"TENANT#{tenant}#ASSET#{asset}",
            "SK": "META#CORE",
            "asset_id": asset,
            "status": "active",
            **extra,
        }
    )


def test_returns_the_live_subset_of_the_candidates(table):
    _core(table, "default", "a1")
    _core(table, "default", "a2")
    assert live_assets.live_among("default", {"a1", "a2", "purged"}) == {"a1", "a2"}


def test_is_keyed_by_tenant_so_another_tenants_asset_is_not_live(table):
    _core(table, "other", "shared-id")
    assert live_assets.live_among("default", {"shared-id"}) == set()


def test_trashed_deleted_and_archived_assets_are_not_live(table):
    _core(table, "default", "live")
    _core(table, "default", "trashed", status="trashed")
    _core(table, "default", "purging", status="purging")
    _core(table, "default", "gone", status="deleted")
    _core(table, "default", "shelved", status="archived")
    candidates = {"live", "trashed", "purging", "gone", "shelved"}
    assert live_assets.live_among("default", candidates) == {"live"}


def test_more_candidates_than_one_batch(table):
    for i in range(0, 250, 2):
        _core(table, "default", f"a{i}")
    got = live_assets.live_among("default", {f"a{i}" for i in range(250)})
    assert got == {f"a{i}" for i in range(0, 250, 2)}


def test_no_candidates_is_an_empty_set_without_a_read(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    ddb = MagicMock()
    assert live_assets.live_among("default", set(), dynamodb=ddb) == set()
    ddb.batch_get_item.assert_not_called()


def test_no_table_configured_is_unknown(monkeypatch):
    monkeypatch.delenv("ASSETS_TABLE_NAME", raising=False)
    assert live_assets.live_among("default", {"a1"}) is None


def test_an_unreadable_table_is_unknown_not_empty(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    ddb = MagicMock()
    ddb.batch_get_item.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "KMS"}}, "BatchGetItem"
    )
    assert live_assets.live_among("default", {"a1"}, dynamodb=ddb) is None


def test_persistently_unprocessed_keys_are_unknown_not_partial(monkeypatch):
    """A partial answer would drop the unread assets from the corpus as if purged."""
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    monkeypatch.setattr(live_assets.time, "sleep", lambda _s: None)
    ddb = MagicMock()
    ddb.batch_get_item.return_value = {
        "Responses": {TABLE: []},
        "UnprocessedKeys": {TABLE: {"Keys": [{"PK": "x", "SK": "y"}]}},
    }
    assert live_assets.live_among("default", {"a1"}, dynamodb=ddb) is None
