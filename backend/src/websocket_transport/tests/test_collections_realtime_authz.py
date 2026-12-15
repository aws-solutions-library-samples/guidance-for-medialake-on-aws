"""Collections subscribe-authorizer hook.

The shared realtime authorizer fails closed for any domain without a hook, so
without this the live collection view could never subscribe. The property worth
pinning is the opposite risk: the hook must not authorize a **tenant member who
cannot read the collection**, since the channel reveals that activity is
happening on a specific collection.

The decision comes from Auth's projection (the collection's row and its ancestors'
rows) and uses the connection's team ids. Only a collection whose projection row has not
arrived yet is read from the Collections table (one consistent ``GetItem``).
"""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from authz import collections
from transport.authorizer import authorize_subscription, clear_registry
from ws.subscribe import connection_teams, parse_teams

TABLE = "test-authz-projection"
CONFIG_TABLE = "test-config"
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


def _put_collection(dynamodb, cid: str = COLLECTION, *, tenant: str = TENANT, **overrides: Any):
    item = {
        "PK": f"RESOURCE#{tenant}#Collection#{cid}",
        "SK": "ROW",
        "entity_type": "Collection",
        "tenant_id": tenant,
        "resource_id": cid,
        "version": 1,
        "path_version": 0,
        "status": "active",
        "owner_kind": "user",
        "owner_id": OWNER,
        "parent_id": None,
        "path": [],
        "inherit": True,
        "grants": {"users": {}, "teams": {}, "tenant": {}},
    }
    item.update(overrides)
    dynamodb.Table(TABLE).put_item(Item=item)


def _grants(users=None, teams=None) -> dict:
    return {"users": users or {}, "teams": teams or {}, "tenant": {}}


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", TABLE)
    # The hook builds its own boto3 resource, which resolves the region from the
    # environment; this suite runs without the backend conftest that pins it.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    # The hook caches its resource across warm invocations; rebuild it inside moto.
    monkeypatch.setattr(collections, "_resource_cache", None, raising=False)
    monkeypatch.setattr(collections, "_settings", None)
    monkeypatch.setenv("TENANTS_TABLE_NAME", CONFIG_TABLE)
    clear_registry()
    collections.register()
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        dynamodb.create_table(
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
        yield dynamodb
    clear_registry()


def _channel(collection_id: str = COLLECTION) -> str:
    return f"collections:collection:{collection_id}"


def _can(user: str, teams=(), channel: str | None = None, tenant: str = TENANT) -> bool:
    return authorize_subscription(
        channel or _channel(),
        connection_tenant=tenant,
        connection_user=user,
        connection_teams=frozenset(teams),
    )


class TestCollectionChannelAuthorization:
    def test_owner_may_subscribe(self, wired):
        _put_collection(wired)
        assert _can(OWNER) is True

    def test_shared_user_may_subscribe(self, wired):
        _put_collection(wired, grants=_grants(users={SHARED: {"level": "viewer"}}))
        assert _can(SHARED) is True

    def test_stranger_in_the_same_tenant_may_not_subscribe(self, wired):
        """The channel reveals activity, so tenant membership is not enough."""
        _put_collection(wired)
        assert _can(STRANGER) is False

    def test_other_tenant_may_not_subscribe(self, wired):
        _put_collection(wired)
        assert _can(OWNER, tenant="other-tenant") is False

    def test_unknown_collection_is_denied(self, wired):
        assert _can(OWNER, channel=_channel("ghost")) is False

    def test_missing_connection_user_is_denied(self, wired):
        _put_collection(wired)
        assert _can("") is False

    def test_missing_tenant_is_denied(self, wired):
        _put_collection(wired)
        assert _can(OWNER, tenant="") is False

    def test_unsupported_scope_is_denied(self, wired):
        """Only the ``collection`` scope has a hook; anything else fails closed."""
        _put_collection(wired)
        assert _can(OWNER, channel=f"collections:asset:{COLLECTION}") is False

    def test_tenant_channel_is_authorized_generically(self, wired):
        """``{domain}:tenant:{id}`` needs no hook — the shared rule covers it."""
        assert _can(STRANGER, channel=f"collections:tenant:{TENANT}") is True

    def test_tenant_channel_for_another_tenant_is_denied(self, wired):
        assert _can(OWNER, channel="collections:tenant:other") is False

    def test_expired_share_may_not_subscribe(self, wired):
        """A time-boxed share must not keep a live channel open forever."""
        _put_collection(
            wired,
            grants=_grants(
                users={SHARED: {"level": "viewer", "expires_at": "2000-01-01T00:00:00Z"}}
            ),
        )
        assert _can(SHARED) is False

    def test_unparseable_expiry_is_expired(self, wired):
        _put_collection(
            wired,
            grants=_grants(users={SHARED: {"level": "viewer", "expires_at": "not-a-date"}}),
        )
        assert _can(SHARED) is False

    def test_future_dated_share_may_subscribe(self, wired):
        _put_collection(
            wired,
            grants=_grants(
                users={SHARED: {"level": "viewer", "expires_at": "2999-01-01T00:00:00Z"}}
            ),
        )
        assert _can(SHARED) is True

    def test_a_deleted_collection_is_not_subscribable_even_by_its_owner(self, wired):
        _put_collection(wired, status="deleted")
        assert _can(OWNER) is False

    def test_a_purged_collection_is_not_subscribable(self, wired):
        _put_collection(wired, status="purged", owner_kind=None, owner_id=None)
        assert _can(OWNER) is False


def _set_tenant_wide(dynamodb, flag: bool | None, tenant: str = TENANT) -> None:
    """Store ``collections.tenant_wide_grants_enabled`` (``None``: nothing stored)."""
    item: dict[str, Any] = {"PK": f"TENANT#{tenant}", "SK": "CONFIG", "status": "active"}
    if flag is not None:
        item["feature_flags"] = {"collections_tenant_wide_grants_enabled": flag}
    dynamodb.Table(CONFIG_TABLE).put_item(Item=item)


class TestTenantWideGrant:
    """Same setting, source and default as the API authorizer."""

    @pytest.fixture
    def shared_with_tenant(self, wired):
        _put_collection(
            wired,
            grants={"users": {}, "teams": {}, "tenant": {TENANT: {"level": "viewer"}}},
        )
        return wired

    def test_it_counts_when_the_tenant_has_no_stored_setting(self, shared_with_tenant):
        _set_tenant_wide(shared_with_tenant, None)
        assert _can(STRANGER) is True

    def test_it_counts_when_the_setting_is_on(self, shared_with_tenant):
        _set_tenant_wide(shared_with_tenant, True)
        assert _can(STRANGER) is True

    def test_it_does_not_count_when_the_setting_is_off(self, shared_with_tenant):
        _set_tenant_wide(shared_with_tenant, False)
        assert _can(STRANGER) is False

    def test_it_does_not_count_when_the_setting_cannot_be_read(
        self, shared_with_tenant, monkeypatch
    ):
        _set_tenant_wide(shared_with_tenant, True)
        monkeypatch.setenv("TENANTS_TABLE_NAME", "")
        assert _can(STRANGER) is False

    def test_it_does_not_count_for_another_tenants_setting(self, shared_with_tenant):
        _set_tenant_wide(shared_with_tenant, False, tenant="other")
        _set_tenant_wide(shared_with_tenant, True)
        assert _can(STRANGER) is True

    def test_an_unset_setting_does_not_widen_what_a_stranger_may_read_without_a_grant(self, wired):
        _put_collection(wired)  # no tenant-wide grant at all
        _set_tenant_wide(wired, True)
        assert _can(STRANGER) is False


class TestTeamAccess:
    def test_a_member_of_the_owning_team_may_subscribe(self, wired):
        _put_collection(wired, owner_kind="team", owner_id="team-a")
        assert _can(STRANGER, teams={"team-a"}) is True

    def test_a_non_member_of_the_owning_team_may_not(self, wired):
        _put_collection(wired, owner_kind="team", owner_id="team-a")
        assert _can(STRANGER, teams={"team-b"}) is False
        assert _can(STRANGER) is False

    def test_a_team_share_lets_a_member_subscribe(self, wired):
        _put_collection(wired, grants=_grants(teams={"team-a": {"level": "viewer"}}))
        assert _can(STRANGER, teams={"team-a"}) is True
        assert _can(STRANGER, teams={"team-b"}) is False

    def test_an_expired_team_share_does_not(self, wired):
        _put_collection(
            wired,
            grants=_grants(
                teams={"team-a": {"level": "viewer", "expires_at": "2000-01-01T00:00:00Z"}}
            ),
        )
        assert _can(STRANGER, teams={"team-a"}) is False

    def test_a_grant_on_an_ancestor_reaches_a_child(self, wired):
        _put_collection(wired, "root", grants=_grants(users={SHARED: {"level": "viewer"}}))
        _put_collection(wired, "kid", parent_id="root", path=["root"])
        assert _can(SHARED, channel=_channel("kid")) is True

    def test_a_child_that_does_not_inherit_hides_the_ancestors_grant(self, wired):
        _put_collection(wired, "root", grants=_grants(users={SHARED: {"level": "viewer"}}))
        _put_collection(wired, "kid", parent_id="root", path=["root"], inherit=False)
        assert _can(SHARED, channel=_channel("kid")) is False

    def test_a_missing_ancestor_row_is_denied(self, wired):
        _put_collection(wired, "kid", parent_id="root", path=["root"])
        assert _can(OWNER, channel=_channel("kid")) is False

    def test_a_tenant_admin_is_not_recognised_on_the_connection(self, wired):
        """The connect context carries no admin flag, so a non-owner admin is denied."""
        _put_collection(wired)
        assert collections.caller_for(TENANT, STRANGER, frozenset())["is_tenant_admin"] is False
        assert _can(STRANGER) is False

    def test_every_team_is_a_member(self):
        caller = collections.caller_for(TENANT, "u", frozenset({"a", "b", ""}))
        assert caller["team_roles"] == {"a": "member", "b": "member"}


class TestConnectionTeamsContext:
    def test_the_claim_string_is_parsed(self):
        assert parse_teams("team-a, team-b,,") == frozenset({"team-a", "team-b"})

    @pytest.mark.parametrize("raw", [None, "", 5, [], {}])
    def test_anything_else_is_no_teams(self, raw):
        assert parse_teams(raw) == frozenset()

    def test_the_teams_come_from_the_authorizer_context(self):
        event = {"requestContext": {"authorizer": {"teams": "team-a,team-b"}}}
        assert connection_teams(event) == frozenset({"team-a", "team-b"})
        assert connection_teams({}) == frozenset()


class TestFailClosedBehaviour:
    def test_unconfigured_table_denies(self, monkeypatch):
        """A hook that cannot reach its table must deny, not allow."""
        monkeypatch.delenv("AUTHZ_PROJECTION_TABLE_NAME", raising=False)
        clear_registry()
        collections.register()
        try:
            assert _can(OWNER) is False
        finally:
            clear_registry()

    def test_a_storage_error_denies(self, wired, monkeypatch):
        _put_collection(wired)

        class Failing:
            def Table(self, _name):  # noqa: N802
                class _T:
                    def get_item(self, **_):
                        raise ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem")

                return _T()

        monkeypatch.setattr(collections, "_resource_cache", Failing())
        assert _can(OWNER) is False

    def test_without_registration_the_channel_is_denied(self, monkeypatch):
        monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", TABLE)
        clear_registry()
        assert _can(OWNER) is False


COLLECTIONS = "test-collections"


@pytest.fixture
def with_collections(wired, monkeypatch):
    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", COLLECTIONS)
    wired.create_table(
        TableName=COLLECTIONS,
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
    return wired


def _put_core(dynamodb, cid: str = COLLECTION, **overrides: Any) -> None:
    """A Collections core row, as the Collections repository stores it."""
    item = {
        "PK": f"TENANT#{TENANT}#COLLECTION#{cid}",
        "SK": "META#CORE",
        "tenant_id": TENANT,
        "collection_id": cid,
        "name": "New",
        "owner": {"kind": "user", "id": OWNER},
        "parent_id": None,
        "path": [],
        "path_version": 0,
        "inherit": True,
        "status": "active",
        "grants": {"users": {}, "teams": {}, "tenant": {}},
        "version": 1,
    }
    item.update(overrides)
    dynamodb.Table(COLLECTIONS).put_item(Item=item)


class TestCollectionsFallback:
    """A collection created a moment ago has no projection row yet."""

    def test_the_owner_may_subscribe_at_once(self, with_collections):
        _put_core(with_collections)
        assert _can(OWNER) is True

    def test_a_stranger_may_not(self, with_collections):
        _put_core(with_collections)
        assert _can(STRANGER) is False

    def test_a_grant_on_the_new_row_counts(self, with_collections):
        _put_core(
            with_collections,
            grants={
                "users": {SHARED: {"level": "viewer", "granted_by": OWNER}},
                "teams": {},
                "tenant": {},
            },
        )
        assert _can(SHARED) is True

    def test_access_is_inherited_from_the_parents_projection_rows(self, with_collections):
        _put_collection(
            with_collections, "parent", grants=_grants(users={SHARED: {"level": "viewer"}})
        )
        _put_core(with_collections, parent_id="parent", path=["parent"])
        assert _can(SHARED) is True
        assert _can(STRANGER) is False

    def test_the_ancestors_are_recorded_for_revocation(self, with_collections):
        _put_collection(with_collections, "parent")
        _put_core(with_collections, parent_id="parent", path=["parent"])
        assert collections.collection_ancestors(_channel(), TENANT) == ["parent"]

    def test_parent_and_child_both_new_the_owner_may_subscribe_and_it_is_tracked(
        self, with_collections
    ):
        _put_core(with_collections, "parent")
        _put_core(with_collections, parent_id="parent", path=["parent"])
        assert _can(OWNER) is True
        assert _can(STRANGER) is False
        assert collections.collection_ancestors(_channel(), TENANT) == ["parent"]

    def test_the_tenant_channel_has_no_ancestors_and_reads_nothing(self, with_collections):
        assert collections.collection_ancestors(f"collections:tenant:{TENANT}", TENANT) == []

    def test_each_use_emits_the_metric_and_a_projected_row_does_not(self, with_collections, capsys):
        import json

        _put_collection(with_collections, "old")
        _put_core(with_collections)
        assert _can(OWNER, channel=_channel("old")) is True
        assert capsys.readouterr().out == ""
        assert _can(OWNER) is True
        lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
        assert len(lines) == 1
        assert lines[0]["CollectionAccessProjectionFallback"] == 1
        emf = lines[0]["_aws"]["CloudWatchMetrics"][0]
        assert emf["Namespace"] == "MediaLake/Authorizer"

    def test_without_the_collections_table_name_a_missing_row_is_denied(
        self, with_collections, monkeypatch
    ):
        _put_core(with_collections)
        monkeypatch.delenv("COLLECTIONS_TABLE_NAME", raising=False)
        assert _can(OWNER) is False

    def test_an_erased_tenant_is_denied(self, with_collections):
        _put_core(with_collections)
        with_collections.Table(TABLE).put_item(
            Item={"PK": f"TENANT_ERASED#{TENANT}", "SK": "MARKER"}
        )
        assert _can(OWNER) is False

    def test_missing_in_both_is_denied(self, with_collections):
        assert _can(OWNER) is False

    def test_a_deleted_collection_is_denied(self, with_collections):
        _put_core(with_collections, status="deleted")
        assert _can(OWNER) is False

    def test_a_missing_ancestor_row_is_denied(self, with_collections):
        _put_core(with_collections, parent_id="parent", path=["parent"])
        assert _can(OWNER) is False

    def test_a_storage_error_on_the_collections_table_denies(self, with_collections, monkeypatch):
        _put_core(with_collections)
        real = with_collections

        class Broken:
            def Table(self, name):  # noqa: N802
                if name == COLLECTIONS:
                    raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetItem")
                return real.Table(name)

        monkeypatch.setattr(collections, "_resource_cache", Broken())
        assert _can(OWNER) is False


class TestOtherHooksKeepWorking:
    def test_a_three_argument_hook_does_not_receive_teams(self):
        from transport.authorizer import register_subscribe_authorizer

        seen: list[tuple] = []
        clear_registry()
        register_subscribe_authorizer("plain", lambda c, t, u: seen.append((c, t, u)) or True)
        try:
            assert authorize_subscription(
                "plain:asset:a1",
                connection_tenant="t1",
                connection_user="u1",
                connection_teams=frozenset({"team-a"}),
            )
        finally:
            clear_registry()
        assert seen == [("plain:asset:a1", "t1", "u1")]

    def test_a_hook_that_declares_teams_receives_them(self):
        from transport.authorizer import register_subscribe_authorizer

        seen: list[frozenset] = []

        def hook(_c, _t, _u, *, connection_teams=frozenset()):
            seen.append(connection_teams)
            return True

        clear_registry()
        register_subscribe_authorizer("teamy", hook)
        try:
            assert authorize_subscription(
                "teamy:asset:a1",
                connection_tenant="t1",
                connection_user="u1",
                connection_teams=frozenset({"team-a"}),
            )
        finally:
            clear_registry()
        assert seen == [frozenset({"team-a"})]
