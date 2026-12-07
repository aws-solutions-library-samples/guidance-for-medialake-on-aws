"""Collections subscribe-authorizer hook.

The shared realtime authorizer fails closed for any domain without a hook, so
without this the live collection view could never subscribe. The property worth
pinning is the opposite risk: the hook must not authorize a **tenant member who
cannot read the collection**, since the channel reveals that activity is
happening on a specific collection.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from authz import collections
from transport.authorizer import authorize_subscription, clear_registry

TABLE = "test-collections-ws-authz"
TENANT = "t-1"
OWNER = "u-owner"
SHARED = "u-shared"
STRANGER = "u-stranger"
COLLECTION = "c-1"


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


def _put_collection(dynamodb, *, tenant=TENANT, owner=OWNER, shared_users=None):
    dynamodb.Table(TABLE).put_item(
        Item={
            "PK": f"TENANT#{tenant}#COLLECTION#{COLLECTION}",
            "SK": "META#CORE",
            "tenant_id": tenant,
            "collection_id": COLLECTION,
            "name": "Q4",
            "owner_id": owner,
            "shared_with_users": shared_users or {},
            "shared_with_teams": {},
        }
    )


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
    # The hook builds its own boto3 resource, which resolves the region from the
    # environment; this suite runs without the backend conftest that pins it.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    # The hook caches its table handle across warm invocations. Every test here
    # reuses the same table name, so without this reset the second test would run
    # against a handle built inside the previous test's moto session.
    monkeypatch.setattr(collections, "_table_cache", None, raising=False)
    clear_registry()
    collections.register()
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        yield dynamodb
    clear_registry()


def _channel(collection_id: str = COLLECTION) -> str:
    return f"collections:collection:{collection_id}"


class TestCollectionChannelAuthorization:
    def test_owner_may_subscribe(self, wired):
        _put_collection(wired)
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=OWNER)
            is True
        )

    def test_shared_user_may_subscribe(self, wired):
        _put_collection(wired, shared_users={SHARED: {"permission": "viewer"}})
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=SHARED)
            is True
        )

    def test_stranger_in_the_same_tenant_may_not_subscribe(self, wired):
        """The channel reveals activity, so tenant membership is not enough."""
        _put_collection(wired)
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=STRANGER)
            is False
        )

    def test_other_tenant_may_not_subscribe(self, wired):
        _put_collection(wired)
        assert (
            authorize_subscription(
                _channel(), connection_tenant="other-tenant", connection_user=OWNER
            )
            is False
        )

    def test_unknown_collection_is_denied(self, wired):
        assert (
            authorize_subscription(
                _channel("ghost"), connection_tenant=TENANT, connection_user=OWNER
            )
            is False
        )

    def test_missing_connection_user_is_denied(self, wired):
        _put_collection(wired)
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user="")
            is False
        )

    def test_missing_tenant_is_denied(self, wired):
        _put_collection(wired)
        assert (
            authorize_subscription(_channel(), connection_tenant="", connection_user=OWNER) is False
        )

    def test_unsupported_scope_is_denied(self, wired):
        """Only the ``collection`` scope has a hook; anything else fails closed."""
        _put_collection(wired)
        assert (
            authorize_subscription(
                f"collections:asset:{COLLECTION}",
                connection_tenant=TENANT,
                connection_user=OWNER,
            )
            is False
        )

    def test_tenant_channel_is_authorized_generically(self, wired):
        """``{domain}:tenant:{id}`` needs no hook — the shared rule covers it."""
        assert (
            authorize_subscription(
                f"collections:tenant:{TENANT}",
                connection_tenant=TENANT,
                connection_user=STRANGER,
            )
            is True
        )

    def test_tenant_channel_for_another_tenant_is_denied(self, wired):
        assert (
            authorize_subscription(
                "collections:tenant:other",
                connection_tenant=TENANT,
                connection_user=OWNER,
            )
            is False
        )

    def test_expired_share_may_not_subscribe(self, wired):
        """A time-boxed share must not keep a live channel open forever."""
        _put_collection(
            wired,
            shared_users={SHARED: {"permission": "viewer", "expires_at": "2000-01-01T00:00:00Z"}},
        )
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=SHARED)
            is False
        )

    def test_future_dated_share_may_subscribe(self, wired):
        _put_collection(
            wired,
            shared_users={SHARED: {"permission": "viewer", "expires_at": "2999-01-01T00:00:00Z"}},
        )
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=SHARED)
            is True
        )


class TestFailClosedBehaviour:
    def test_unconfigured_table_denies(self, monkeypatch):
        """A hook that cannot reach its table must deny, not allow."""
        monkeypatch.delenv("COLLECTIONS_TABLE_NAME", raising=False)
        clear_registry()
        collections.register()
        try:
            assert (
                authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=OWNER)
                is False
            )
        finally:
            clear_registry()

    def test_without_registration_the_channel_is_denied(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        clear_registry()
        assert (
            authorize_subscription(_channel(), connection_tenant=TENANT, connection_user=OWNER)
            is False
        )
