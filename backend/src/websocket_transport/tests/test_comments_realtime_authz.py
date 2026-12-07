"""Comments subscribe-authorizer hook.

The shared realtime authorizer fails closed for any domain without a hook, so
without this a live comment thread could never subscribe. The property worth
pinning is the opposite risk: the hook must not authorize a channel for an asset
that does not exist in the connection's tenant, and must fail closed on the
tenant-broadcast/unknown-scope shapes.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from authz import comments
from transport.authorizer import authorize_subscription, clear_registry

TABLE = "test-assets-ws-authz"
TENANT = "t-1"
USER = "u-1"
ASSET = "ast-1"


def _create_table(dynamodb):
    return dynamodb.create_table(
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


def _put_asset(dynamodb, *, tenant=TENANT, asset=ASSET):
    dynamodb.Table(TABLE).put_item(
        Item={
            "PK": f"TENANT#{tenant}#ASSET#{asset}",
            "SK": "META#CORE",
            "tenant_id": tenant,
            "asset_id": asset,
            "status": "active",
        }
    )


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    comments._table_cache = None
    clear_registry()
    comments.register()
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        yield dynamodb
    clear_registry()
    comments._table_cache = None


def _authz(channel):
    return authorize_subscription(channel, connection_tenant=TENANT, connection_user=USER)


def test_authorizes_asset_comment_channel_for_existing_asset(wired):
    _put_asset(wired)
    assert _authz(f"comments:asset:{ASSET}") is True


def test_denies_when_asset_absent(wired):
    assert _authz("comments:asset:ast-missing") is False


def test_denies_cross_tenant_asset(wired):
    _put_asset(wired, tenant="other-tenant")
    # Channel id is the asset, but it lives in a different tenant partition.
    assert _authz(f"comments:asset:{ASSET}") is False


def test_denies_unknown_scope(wired):
    _put_asset(wired)
    assert _authz(f"comments:entity:{ASSET}") is False  # entity not wired in v1


def test_denies_malformed_channel(wired):
    assert _authz("comments:asset") is False
    assert _authz("garbage") is False


def test_denies_without_table_configured(monkeypatch):
    monkeypatch.delenv("ASSETS_TABLE_NAME", raising=False)
    comments._table_cache = None
    clear_registry()
    comments.register()
    assert (
        authorize_subscription(
            f"comments:asset:{ASSET}", connection_tenant=TENANT, connection_user=USER
        )
        is False
    )
    clear_registry()
