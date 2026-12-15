"""Dropping collection subscriptions when an access change lowers a subscriber below viewer.

Runs the real worker against moto: a connections table holding real connection and
subscription rows (written by the repository and registry the transport uses) and an
``authz-projection`` table. The collection's own facts come from the event; its
ancestors' come from the projection.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws
from shared_utilities.authz_projection_reader import ProjectionUnavailable

from transport.registry import ChannelRegistry
from ws import access_revocation as worker
from ws.connections import ConnectionRepository
from ws.subscribe import handle_subscribe

PROJECTION = "test-authz-projection"
CONNECTIONS = "test-ws-connections"
TENANT = "t-1"
COLLECTION = "c-1"
CHANNEL = f"collections:collection:{COLLECTION}"
NOW = datetime(2026, 12, 8, 10, 0, 5, tzinfo=UTC)


def _table(dynamodb, name: str):
    return dynamodb.create_table(
        TableName=name,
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


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("CONNECTIONS_TABLE", CONNECTIONS)
    monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", PROJECTION)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _table(dynamodb, PROJECTION)
        _table(dynamodb, CONNECTIONS)
        monkeypatch.setattr(worker, "_dynamodb", dynamodb)
        connections = ConnectionRepository(table=dynamodb.Table(CONNECTIONS))
        registry = ChannelRegistry(table=dynamodb.Table(CONNECTIONS))
        monkeypatch.setattr(worker, "_connections", connections)
        monkeypatch.setattr(worker, "_registry", registry)
        yield Harness(dynamodb, connections, registry)


class Harness:
    def __init__(self, dynamodb, connections, registry):
        self.dynamodb, self.connections, self.registry = dynamodb, connections, registry

    def connect(self, connection_id: str, user: str, teams: str = "", tenant: str = TENANT):
        self.connections.store_connection(connection_id, user, tenant, teams=teams)
        self.registry.subscribe(tenant, CHANNEL, connection_id)

    def subscribed(self) -> set[str]:
        return set(self.registry.list_channel_connections(TENANT, CHANNEL))

    def project(self, cid: str, **overrides: Any) -> None:
        item = {
            "PK": f"RESOURCE#{TENANT}#Collection#{cid}",
            "SK": "ROW",
            "tenant_id": TENANT,
            "resource_id": cid,
            "version": 1,
            "path_version": 0,
            "status": "active",
            "owner_kind": "user",
            "owner_id": "owner",
            "parent_id": None,
            "path": [],
            "inherit": True,
            "grants": {"users": {}, "teams": {}, "tenant": {}},
        }
        item.update(overrides)
        self.dynamodb.Table(PROJECTION).put_item(Item=item)


def _detail(**overrides: Any) -> dict:
    detail = {
        "event_id": "evt-1",
        "tenant_id": TENANT,
        "collection_id": COLLECTION,
        "version": 5,
        "pathVersion": 0,
        "status": "active",
        "owner": {"kind": "user", "id": "owner"},
        "parent_id": None,
        "path": [],
        "inherit": True,
        "grants": {"users": {}, "teams": {}, "tenant": {}},
    }
    detail.update(overrides)
    return detail


def _run(env, tenant_wide: bool = False, **overrides: Any) -> tuple[int, int]:
    return worker.drop_unreadable_subscriptions(
        _detail(**overrides),
        dynamodb=env.dynamodb,
        projection_table=PROJECTION,
        connections=env.connections,
        registry=env.registry,
        now=NOW,
        tenant_wide_allowed=lambda _tenant: tenant_wide,
    )


class TestTenantWideGrant:
    """A tenant-wide grant keeps a subscription only while the tenant setting is on."""

    GRANTS = {"users": {}, "teams": {}, "tenant": {TENANT: {"level": "viewer"}}}

    def test_a_subscriber_who_reads_through_a_tenant_wide_grant_keeps_it_when_the_setting_is_on(
        self, env
    ):
        env.connect("c-member", "u-member")
        assert _run(env, tenant_wide=True, grants=self.GRANTS) == (1, 0)
        assert env.subscribed() == {"c-member"}

    def test_the_subscription_is_dropped_when_the_setting_is_off(self, env):
        env.connect("c-member", "u-member")
        assert _run(env, tenant_wide=False, grants=self.GRANTS) == (1, 1)
        assert env.subscribed() == set()

    def test_the_default_reads_the_setting_the_subscribe_check_reads(self, env, monkeypatch):
        from authz import collections

        asked: list[str] = []
        monkeypatch.setattr(
            collections, "tenant_wide_allowed", lambda tenant: asked.append(tenant) or True
        )
        env.connect("c-member", "u-member")
        assert worker.drop_unreadable_subscriptions(
            _detail(grants=self.GRANTS),
            dynamodb=env.dynamodb,
            projection_table=PROJECTION,
            connections=env.connections,
            registry=env.registry,
            now=NOW,
        ) == (1, 0)
        assert asked == [TENANT]

    def test_the_setting_is_not_read_when_nobody_is_subscribed(self, env):
        def boom(_tenant: str) -> bool:
            raise AssertionError("read the setting with no subscribers")

        assert worker.drop_unreadable_subscriptions(
            _detail(grants=self.GRANTS),
            dynamodb=env.dynamodb,
            projection_table=PROJECTION,
            connections=env.connections,
            registry=env.registry,
            now=NOW,
            tenant_wide_allowed=boom,
        ) == (0, 0)


class TestDropsWhatCannotRead:
    def test_a_revoked_user_loses_the_subscription_and_the_others_keep_theirs(self, env):
        env.connect("c-owner", "owner")
        env.connect("c-shared", "u-shared")
        env.connect("c-revoked", "u-revoked")
        grants = {"users": {"u-shared": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        checked, dropped = _run(env, grants=grants)
        assert (checked, dropped) == (3, 1)
        assert env.subscribed() == {"c-owner", "c-shared"}

    def test_the_connection_side_row_is_removed_too(self, env):
        env.connect("c-revoked", "u-revoked")
        _run(env)
        assert env.registry.list_connection_channels("c-revoked") == []

    def test_lowering_a_level_that_still_reads_keeps_the_subscription(self, env):
        env.connect("c-1", "u-1")
        grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        assert _run(env, grants=grants) == (1, 0)
        assert env.subscribed() == {"c-1"}

    def test_a_team_member_keeps_it_while_the_team_share_stands(self, env):
        env.connect("c-1", "u-1", teams="team-a,team-b")
        grants = {"users": {}, "teams": {"team-a": {"level": "viewer"}}, "tenant": {}}
        assert _run(env, grants=grants) == (1, 0)

    def test_removing_the_team_share_drops_its_members(self, env):
        env.connect("c-member", "u-1", teams="team-a")
        env.connect("c-other", "u-2", teams="team-b")
        assert _run(env) == (2, 2)
        assert env.subscribed() == set()

    def test_an_expired_grant_drops_the_subscription(self, env):
        env.connect("c-1", "u-1")
        grants = {
            "users": {"u-1": {"level": "editor", "expiresAt": "2020-01-01T00:00:00Z"}},
            "teams": {},
            "tenant": {},
        }
        assert _run(env, grants=grants) == (1, 1)

    def test_a_deleted_collection_drops_everyone_even_the_owner(self, env):
        env.connect("c-owner", "owner")
        assert _run(env, status="deleted") == (1, 1)

    def test_a_purged_collection_drops_everyone(self, env):
        env.connect("c-owner", "owner")
        env.connect("c-shared", "u-1")
        grants = {"users": {"u-1": {"level": "admin"}}, "teams": {}, "tenant": {}}
        assert _run(env, status="purged", grants=grants) == (2, 2)

    def test_a_subscription_whose_connection_is_gone_is_cleaned_up(self, env):
        env.registry.subscribe(TENANT, CHANNEL, "c-ghost")
        assert _run(env) == (1, 1)
        assert env.subscribed() == set()

    def test_a_connection_of_another_tenant_is_never_kept(self, env):
        env.connections.store_connection("c-x", "owner", "other-tenant")
        env.registry.subscribe(TENANT, CHANNEL, "c-x")
        assert _run(env) == (1, 1)

    def test_an_event_for_a_channel_nobody_is_on_does_nothing(self, env):
        assert _run(env) == (0, 0)

    def test_only_the_changed_collections_channel_is_touched(self, env):
        other = "collections:collection:c-2"
        env.connect("c-1", "u-1")
        env.registry.subscribe(TENANT, other, "c-1")
        _run(env)
        assert env.registry.list_channel_connections(TENANT, other) == ["c-1"]


class TestAncestorsAndOrdering:
    def test_a_grant_on_an_ancestor_keeps_a_child_subscription(self, env):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.connect("c-1", "u-1")
        assert _run(env, parent_id="root", path=["root"]) == (1, 0)

    def test_a_child_that_stops_inheriting_loses_the_ancestors_grant(self, env):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.connect("c-1", "u-1")
        assert _run(env, parent_id="root", path=["root"], inherit=False) == (1, 1)

    def test_an_unprojected_ancestor_fails_the_record_so_it_is_retried(self, env):
        env.connect("c-1", "u-1")
        with pytest.raises(ProjectionUnavailable):
            _run(env, parent_id="root", path=["root"])
        assert env.subscribed() == {"c-1"}  # nothing was dropped on a guess

    def test_the_event_is_used_not_a_projection_that_has_not_caught_up(self, env):
        """The projection still holds the grant (version 4); the event removed it (5)."""
        env.project(
            COLLECTION,
            version=4,
            grants={"users": {"u-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        env.connect("c-1", "u-1")
        assert _run(env, version=5) == (1, 1)

    def test_an_event_older_than_the_projection_is_ignored(self, env):
        """Replaying an old revoke must not drop a user who has since been re-granted."""
        env.project(
            COLLECTION,
            version=7,
            grants={"users": {"u-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        env.connect("c-1", "u-1")
        assert _run(env, version=5) == (0, 0)
        assert env.subscribed() == {"c-1"}

    def test_an_equal_version_is_evaluated(self, env):
        env.project(COLLECTION, version=5)
        env.connect("c-1", "u-1")
        assert _run(env, version=5) == (1, 1)

    def test_a_newer_path_version_at_the_same_version_wins(self, env):
        env.project(COLLECTION, version=5, path_version=2)
        env.connect("c-1", "u-1")
        assert _run(env, version=5, pathVersion=1) == (0, 0)


class TestDescendantSubscriptions:
    """A change on an ancestor re-checks the subscriptions of its descendants.

    ``root`` holds a viewer grant for ``u-1``. ``child`` (channel ``collections:collection:child``)
    inherits it and ``grandchild`` inherits through ``child``. The subscription records its
    path when it is made, so the event on ``root`` can find it.
    """

    ROOT_EVENT = {"collection_id": "root", "parent_id": None, "path": []}

    def _tree(self, env, *, child_grants=None):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.project(
            "child",
            parent_id="root",
            path=["root"],
            grants=child_grants or {"users": {}, "teams": {}, "tenant": {}},
        )
        env.project("grandchild", parent_id="child", path=["root", "child"])

    def _subscribe(self, env, connection_id, collection, ancestors, user="u-1"):
        env.connections.store_connection(connection_id, user, TENANT)
        env.registry.subscribe(
            TENANT, f"collections:collection:{collection}", connection_id, ancestors=ancestors
        )

    def _on(self, env, collection):
        return set(
            env.registry.list_channel_connections(TENANT, f"collections:collection:{collection}")
        )

    def test_a_revoked_grant_on_the_ancestor_drops_descendant_subscriptions(self, env):
        self._tree(env)
        self._subscribe(env, "x-child", "child", ["root"])
        self._subscribe(env, "x-grand", "grandchild", ["root", "child"])
        # The event removes u-1's grant on root.
        checked, dropped = _run(env, **self.ROOT_EVENT, version=5)
        assert (checked, dropped) == (2, 2)
        assert self._on(env, "child") == set()
        assert self._on(env, "grandchild") == set()

    def test_the_index_rows_go_with_the_subscription(self, env):
        self._tree(env)
        self._subscribe(env, "x-grand", "grandchild", ["root", "child"])
        _run(env, **self.ROOT_EVENT, version=5)
        for ancestor in ("root", "child"):
            assert env.registry.list_descendant_subscriptions(TENANT, ancestor) == ([], False)

    def test_a_descendant_subscriber_who_still_reads_keeps_it(self, env):
        self._tree(env)
        self._subscribe(env, "x-child", "child", ["root"])
        grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        assert _run(env, **self.ROOT_EVENT, version=5, grants=grants) == (1, 0)
        assert self._on(env, "child") == {"x-child"}

    def test_a_descendant_with_its_own_grant_keeps_it_when_the_ancestors_goes(self, env):
        self._tree(
            env,
            child_grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        self._subscribe(env, "x-child", "child", ["root"])
        assert _run(env, **self.ROOT_EVENT, version=5) == (1, 0)

    def test_a_descendant_that_stopped_inheriting_is_not_touched_by_a_loss_above(self, env):
        self._tree(env, child_grants={"users": {}, "teams": {}, "tenant": {}})
        env.project(
            "child",
            parent_id="root",
            path=["root"],
            inherit=False,
            grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        self._subscribe(env, "x-child", "child", ["root"])
        assert _run(env, **self.ROOT_EVENT, version=5) == (1, 0)

    def test_the_other_users_subscription_below_is_kept(self, env):
        self._tree(
            env, child_grants={"users": {"u-2": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        self._subscribe(env, "x-1", "child", ["root"], user="u-1")
        self._subscribe(env, "x-2", "child", ["root"], user="u-2")
        _run(env, **self.ROOT_EVENT, version=5)
        assert self._on(env, "child") == {"x-2"}

    def test_a_deleted_ancestor_drops_what_only_read_through_it(self, env):
        self._tree(env)
        self._subscribe(env, "x-child", "child", ["root"])
        grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        assert _run(env, **self.ROOT_EVENT, version=5, grants=grants, status="deleted") == (1, 1)

    def test_a_descendant_with_no_projected_row_is_dropped(self, env):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        self._subscribe(env, "x-ghost", "ghost", ["root"])
        grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        assert _run(env, **self.ROOT_EVENT, version=5, grants=grants) == (1, 1)

    def test_an_unavailable_projection_fails_the_record_and_drops_nothing(self, env):
        self._tree(env)
        self._subscribe(env, "x-child", "child", ["root"])
        with patch.object(worker, "read_collection_path", side_effect=ProjectionUnavailable("x")):
            with pytest.raises(ProjectionUnavailable):
                _run(env, **self.ROOT_EVENT, version=5)
        assert self._on(env, "child") == {"x-child"}

    def test_a_stale_event_leaves_descendants_alone(self, env):
        self._tree(env)
        env.project("root", version=9)
        self._subscribe(env, "x-child", "child", ["root"])
        assert _run(env, **self.ROOT_EVENT, version=5) == (0, 0)
        assert self._on(env, "child") == {"x-child"}

    def test_the_recheck_is_bounded_and_says_so(self, env, monkeypatch):
        self._tree(env)
        monkeypatch.setattr(worker, "MAX_DESCENDANT_SUBSCRIPTIONS", 1)
        self._subscribe(env, "x-1", "child", ["root"])
        self._subscribe(env, "x-2", "child", ["root"])
        checked, dropped = _run(env, **self.ROOT_EVENT, version=5)
        assert (checked, dropped) == (1, 1)
        assert len(self._on(env, "child")) == 1  # the other waits for its next re-check

    def test_a_move_refreshes_the_ancestors_of_a_direct_subscriber(self, env):
        env.project(
            "new-parent", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.project("old-parent")
        env.project("child", parent_id="old-parent", path=["old-parent"])
        self._subscribe(env, "x-child", "child", ["old-parent"])
        grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        _run(
            env,
            collection_id="child",
            parent_id="new-parent",
            path=["new-parent"],
            version=5,
            grants=grants,
        )
        assert env.registry.list_descendant_subscriptions(TENANT, "old-parent") == ([], False)
        assert env.registry.list_descendant_subscriptions(TENANT, "new-parent") == (
            [("x-child", "collections:collection:child")],
            False,
        )


class TestSubscribeRecordsTheAncestors:
    def test_subscribing_a_collection_records_its_path(self, env, monkeypatch):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.project("child", parent_id="root", path=["root"])
        from authz import collections as authz_collections
        from transport.authorizer import clear_registry

        clear_registry()
        authz_collections.register()
        monkeypatch.setattr(authz_collections, "_dynamodb", lambda: env.dynamodb)
        monkeypatch.setattr(authz_collections, "tenant_wide_allowed", lambda _t: False)
        event = {"requestContext": {"authorizer": {"tenantId": TENANT, "userId": "u-1"}}}
        env.connections.store_connection("x-1", "u-1", TENANT)
        result = handle_subscribe(
            event, "x-1", {"channel": "collections:collection:child"}, registry=env.registry
        )
        assert result == {"statusCode": 200}
        assert env.registry.list_descendant_subscriptions(TENANT, "root") == (
            [("x-1", "collections:collection:child")],
            False,
        )

    def test_a_subscription_that_cannot_be_tracked_is_refused(self, env, monkeypatch):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        from authz import collections as authz_collections
        from transport.authorizer import clear_registry

        clear_registry()
        authz_collections.register()
        monkeypatch.setattr(authz_collections, "_dynamodb", lambda: env.dynamodb)
        monkeypatch.setattr(authz_collections, "tenant_wide_allowed", lambda _t: False)
        monkeypatch.setattr(
            authz_collections,
            "collection_ancestors",
            MagicMock(side_effect=ProjectionUnavailable("x")),
        )
        from transport import authorizer

        authorizer.register_ancestor_resolver("collections", authz_collections.collection_ancestors)
        event = {"requestContext": {"authorizer": {"tenantId": TENANT, "userId": "u-1"}}}
        result = handle_subscribe(
            event, "x-1", {"channel": "collections:collection:root"}, registry=env.registry
        )
        assert result["statusCode"] == 503
        assert env.registry.list_channel_connections(TENANT, "collections:collection:root") == []


class TestPathRewriteBlocked:
    def test_a_blocked_collection_in_the_chain_drops_its_subscribers(self, env):
        env.project(
            "root", grants={"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        env.connect("c-1", "u-1")
        assert _run(env, parent_id="root", path=["root"], pathRewriteBlocked=True) == (1, 1)

    def test_the_row_from_the_event_carries_the_flag(self):
        assert (
            worker.row_from_event(_detail(pathRewriteBlocked=True))["path_rewrite_blocked"] is True
        )
        assert worker.row_from_event(_detail())["path_rewrite_blocked"] is False


class TestMalformedEvents:
    @pytest.mark.parametrize(
        "bad",
        [
            {"tenant_id": ""},
            {"collection_id": None},
            {"status": "weird"},
            {"path": "root"},
            {"version": "5"},
            {"version": True},
        ],
    )
    def test_a_malformed_event_is_refused(self, env, bad):
        env.connect("c-1", "u-1")
        with pytest.raises(worker.MalformedEvent):
            _run(env, **bad)
        assert env.subscribed() == {"c-1"}

    def test_the_row_from_an_event_has_the_access_module_shape(self):
        row = worker.row_from_event(
            _detail(
                grants={
                    "users": {"u": {"level": "viewer", "expiresAt": "2099-01-01T00:00:00Z"}},
                    "teams": {},
                    "tenant": {TENANT: {"level": "viewer"}},
                }
            )
        )
        assert row["owner"] == {"kind": "user", "id": "owner"}
        assert row["grants"]["users"]["u"]["expiresAt"] == "2099-01-01T00:00:00Z"
        assert row["grants"]["tenant"] == {"level": "viewer"}


class TestHandler:
    def _record(self, message_id: str, detail: dict | str | None = None, **envelope: Any) -> dict:
        body = {
            "source": "media-lake.collections",
            "detail-type": "CollectionAccessChanged",
            "detail": _detail() if detail is None else detail,
            **envelope,
        }
        return {
            "messageId": message_id,
            "body": body if isinstance(detail, str) else json.dumps(body),
        }

    def _invoke(self, records: list[dict]) -> dict:
        context = MagicMock()
        context.function_name = "ws-access-revocation"
        context.memory_limit_in_mb = 128
        context.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:x"
        context.aws_request_id = "req-1"
        return worker.handler({"Records": records}, context)

    def test_a_batch_drops_and_reports_no_failures(self, env):
        env.connect("c-1", "u-1")
        assert self._invoke([self._record("m1")]) == {"batchItemFailures": []}
        assert env.subscribed() == set()

    def test_a_malformed_message_is_reported_and_the_rest_still_runs(self, env):
        env.connect("c-1", "u-1")
        records = [
            {"messageId": "bad-json", "body": "{"},
            self._record("not-ours", source="media-lake.other"),
            self._record("m3"),
        ]
        result = self._invoke(records)
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == [
            "bad-json",
            "not-ours",
        ]
        assert env.subscribed() == set()

    def test_a_storage_failure_is_reported_for_redelivery(self, env, monkeypatch):
        env.connect("c-1", "u-1")

        def boom(*_a, **_k):
            raise RuntimeError("table unavailable")

        monkeypatch.setattr(worker, "drop_unreadable_subscriptions", boom)
        result = self._invoke([self._record("m1")])
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}

    def test_an_unprojected_ancestor_is_reported_for_redelivery(self, env):
        env.connect("c-1", "u-1")
        record = self._record("m1", _detail(parent_id="root", path=["root"]))
        assert self._invoke([record]) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}


class TestSubscribeAndDropRoundTrip:
    """The subscribe check and the drop worker agree, so a drop is never followed by an
    immediate re-subscribe that succeeds on the same facts."""

    def test_after_the_drop_the_same_user_cannot_subscribe_again(self, env, monkeypatch):
        from authz import collections as collections_hook
        from transport.authorizer import clear_registry

        monkeypatch.setattr(collections_hook, "_resource_cache", env.dynamodb)
        clear_registry()
        collections_hook.register()
        try:
            grants = {"users": {"u-1": {"level": "viewer"}}, "teams": {}, "tenant": {}}
            env.project(COLLECTION, version=4, grants=grants)
            event = {
                "requestContext": {"authorizer": {"tenantId": TENANT, "userId": "u-1", "teams": ""}}
            }
            assert (
                handle_subscribe(event, "c-1", {"channel": CHANNEL}, registry=env.registry)[
                    "statusCode"
                ]
                == 200
            )
            env.connections.store_connection("c-1", "u-1", TENANT)

            # The grant is revoked: the projection consumer writes version 5, the worker drops.
            env.project(COLLECTION, version=5)
            assert _run(env, version=5) == (1, 1)
            assert env.subscribed() == set()
            assert (
                handle_subscribe(event, "c-1", {"channel": CHANNEL}, registry=env.registry)[
                    "statusCode"
                ]
                == 403
            )
        finally:
            clear_registry()


def test_the_subscribe_handler_passes_the_connections_teams_to_the_authorizer():
    event = {"requestContext": {"authorizer": {"tenantId": "t", "userId": "u", "teams": "a,b"}}}
    registry = MagicMock()
    with patch("transport.authorizer.authorize_subscription", return_value=True) as authorize:
        handle_subscribe(event, "c1", {"channel": "collections:collection:x"}, registry=registry)
    assert authorize.call_args.kwargs["connection_teams"] == frozenset({"a", "b"})
