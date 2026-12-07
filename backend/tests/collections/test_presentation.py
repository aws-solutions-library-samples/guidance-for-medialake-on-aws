"""Collections presentation + listing — the caller-facing contract.

These pin three properties of the caller-facing contract:

1. **The response must not leak the ACL.** ``shared_with_users`` /
   ``shared_with_teams`` are the access-control list; a viewer could otherwise
   enumerate everyone with access. The member list is served by
   ``/collections/{id}/members``, gated on ``collections.members:list``.
2. **Caller-relative fields must be present.** The UI requires ``isShared`` and
   ``isFavorite``; omitting them yields `undefined` at runtime.
3. **List filters must be applied server-side.** The dashboard's "My" and
   "Shared with me" widgets differ only by ``isShared``, so ignoring the filter
   silently renders two identical lists.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-collections-presentation"
TENANT = "tenant-1"
OWNER = "user-owner"
OTHER = "user-other"
TEAM = "team-1"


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
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _items(asset_ids):
    """Whole-asset item inputs for the ids (items, not asset ids)."""
    return [{"ref": {"kind": "asset", "assetId": a}} for a in asset_ids]


def _keys(asset_ids):
    return [f"ASSET#{a}" for a in asset_ids]


def _ids(keys):
    return {k.removeprefix("ASSET#") for k in keys}


@pytest.fixture
def ctx():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        repo = CollectionsRepository(TABLE, TENANT)
        service = CollectionsService(repo)
        service.seed_default_type(TENANT)
        yield service, repo


def _caller(user_id=OWNER, **kw):
    from domain.services import Caller

    return Caller(user_id, **kw)


def _create(service, name="Campaign", **kw):
    return service.create_collection(
        name=name, caller=kw.pop("caller", _caller()), tenant_id=TENANT, **kw
    )


# --- ACL must not leak -----------------------------------------------------


class TestAclIsNotLeaked:
    def test_sharing_maps_absent_from_the_response(self, ctx):
        service, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        fresh = service.get_collection(collection.collection_id, _caller())

        data = service.present(fresh, _caller())
        assert "shared_with_users" not in data
        assert "shared_with_teams" not in data

    def test_a_viewer_cannot_enumerate_other_principals(self, ctx):
        """The load-bearing privacy property."""
        service, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        service.add_member(collection.collection_id, "user-secret", _caller(), permission="editor")

        viewer = _caller(OTHER)
        fresh = service.get_collection(collection.collection_id, viewer)
        data = service.present(fresh, viewer)
        assert "user-secret" not in json.dumps(data)

    def test_share_count_is_exposed_instead(self, ctx):
        service, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller())
        fresh = service.get_collection(collection.collection_id, _caller())
        data = service.present(fresh, _caller())
        assert data["share_count"] == 1
        assert data["is_shared"] is True

    def test_unshared_collection_reports_not_shared(self, ctx):
        service, _ = ctx
        collection = _create(service)
        data = service.present(collection, _caller())
        assert data["is_shared"] is False
        assert data["share_count"] == 0


# --- caller-relative fields ----------------------------------------------


class TestCallerRelativeFields:
    def test_is_favorite_reflects_the_caller(self, ctx):
        service, _ = ctx
        collection = _create(service)
        assert service.present(collection, _caller())["is_favorite"] is False

        service.add_favorite(collection.collection_id, _caller())
        assert service.present(collection, _caller())["is_favorite"] is True
        # ...and is per-user, so a shared viewer sees their own state.
        service.add_member(collection.collection_id, OTHER, _caller())
        fresh = service.get_collection(collection.collection_id, _caller(OTHER))
        assert service.present(fresh, _caller(OTHER))["is_favorite"] is False

    def test_permissions_block_matches_the_capability_matrix(self, ctx):
        service, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="admin")
        fresh = service.get_collection(collection.collection_id, _caller(OTHER))

        data = service.present(fresh, _caller(OTHER))
        # A shared admin can edit and share but never delete.
        assert data["permissions"]["can_edit"] is True
        assert data["permissions"]["can_share"] is True
        assert data["permissions"]["can_delete"] is False

    def test_owner_permissions_are_full(self, ctx):
        service, _ = ctx
        collection = _create(service)
        data = service.present(collection, _caller())
        assert data["permissions"] == {
            "can_edit": True,
            "can_delete": True,
            "can_share": True,
        }

    def test_my_permission_labels(self, ctx):
        service, _ = ctx
        collection = _create(service)
        assert service.present(collection, _caller())["my_permission"] == "owner"

        service.add_member(collection.collection_id, OTHER, _caller(), permission="editor")
        fresh = service.get_collection(collection.collection_id, _caller(OTHER))
        assert service.present(fresh, _caller(OTHER))["my_permission"] == "editor"

    def test_tenant_admin_sees_admin_permission(self, ctx):
        service, _ = ctx
        collection = _create(service)
        admin = _caller("root", is_tenant_admin=True)
        assert service.present(collection, admin)["my_permission"] == "admin"

    def test_present_many_resolves_favorites_in_one_pass(self, ctx):
        service, _ = ctx
        a = _create(service, "A")
        _create(service, "B")
        service.add_favorite(a.collection_id, _caller())

        collections, _cursor = service.list_collections(_caller())
        presented = service.present_many(collections, _caller())
        by_name = {p["name"]: p for p in presented}
        assert by_name["A"]["is_favorite"] is True
        assert by_name["B"]["is_favorite"] is False


# --- list filters ---------------------------------------------------------


class TestListFilters:
    def test_is_shared_separates_owned_from_shared(self, ctx):
        """The dashboard's two widgets differ only by this filter."""
        service, _ = ctx
        mine = _create(service, "Mine")
        theirs = service.create_collection(name="Theirs", caller=_caller(OTHER), tenant_id=TENANT)
        service.add_member(theirs.collection_id, OWNER, _caller(OTHER), permission="viewer")

        owned, _ = service.list_collections(_caller(), is_shared=False)
        assert [c.collection_id for c in owned] == [mine.collection_id]

        shared, _ = service.list_collections(_caller(), is_shared=True)
        assert [c.collection_id for c in shared] == [theirs.collection_id]

    def test_unfiltered_list_returns_both(self, ctx):
        service, _ = ctx
        _create(service, "Mine")
        theirs = service.create_collection(name="Theirs", caller=_caller(OTHER), tenant_id=TENANT)
        service.add_member(theirs.collection_id, OWNER, _caller(OTHER))
        everything, _ = service.list_collections(_caller())
        assert len(everything) == 2

    def test_search_matches_name_and_description(self, ctx):
        service, _ = ctx
        _create(service, "Holiday Campaign")
        _create(service, "Archive", description="old holiday assets")
        _create(service, "Unrelated")
        found, _ = service.list_collections(_caller(), search="holiday")
        assert {c.name for c in found} == {"Holiday Campaign", "Archive"}

    def test_search_is_case_insensitive(self, ctx):
        service, _ = ctx
        _create(service, "Holiday")
        found, _ = service.list_collections(_caller(), search="HOLI")
        assert len(found) == 1

    def test_owner_filter(self, ctx):
        service, _ = ctx
        _create(service, "Mine")
        service.create_collection(name="Theirs", caller=_caller(OTHER), tenant_id=TENANT)
        found, _ = service.list_collections(_caller("root", is_tenant_admin=True), owner_id=OTHER)
        assert [c.name for c in found] == ["Theirs"]

    def test_team_filter(self, ctx):
        service, _ = ctx
        _create(service, "User owned")
        _create(
            service,
            "Team owned",
            owner_team_id=TEAM,
            caller=_caller(team_roles={TEAM: "member"}),
        )
        found, _ = service.list_collections(_caller(team_roles={TEAM: "member"}), team_id=TEAM)
        assert [c.name for c in found] == ["Team owned"]

    def test_type_filter(self, ctx):
        service, _ = ctx
        service.create_collection_type(
            tenant_id=TENANT, type_id="campaign", name="Campaign", caller=_caller()
        )
        _create(service, "Default type")
        _create(service, "Campaign type", collection_type_id="campaign")
        found, _ = service.list_collections(_caller(), collection_type_id="campaign")
        assert [c.name for c in found] == ["Campaign type"]

    def test_root_only_filter(self, ctx):
        service, _ = ctx
        root = _create(service, "Root")
        _create(service, "Child", parent_collection_id=root.collection_id)
        found, _ = service.list_collections(_caller(), root_only=True)
        assert [c.name for c in found] == ["Root"]

    def test_parent_filter(self, ctx):
        service, _ = ctx
        root = _create(service, "Root")
        _create(service, "Child", parent_collection_id=root.collection_id)
        found, _ = service.list_collections(_caller(), parent_collection_id=root.collection_id)
        assert [c.name for c in found] == ["Child"]

    def test_creation_source_and_pipeline_filters(self, ctx):
        service, _ = ctx
        _create(service, "Manual")
        _create(
            service,
            "From pipeline",
            creation_context={
                "source": "pipeline",
                "pipeline_id": "p-1",
                "execution_id": "e-1",
                "node_id": "n-1",
            },
        )
        by_source, _ = service.list_collections(_caller(), creation_source="pipeline")
        assert [c.name for c in by_source] == ["From pipeline"]

        by_pipeline, _ = service.list_collections(_caller(), pipeline_id="p-1")
        assert [c.name for c in by_pipeline] == ["From pipeline"]

        no_match, _ = service.list_collections(_caller(), pipeline_id="p-other")
        assert no_match == []

    def test_list_never_returns_unreadable_collections(self, ctx):
        service, _ = ctx
        service.create_collection(name="Private", caller=_caller(OTHER), tenant_id=TENANT)
        found, _ = service.list_collections(_caller())
        assert found == []

    def test_sorting_by_name(self, ctx):
        service, _ = ctx
        for name in ("Charlie", "alpha", "Bravo"):
            _create(service, name)
        found, _ = service.list_collections(_caller(), sort_by="name", sort_order="asc")
        assert [c.name for c in found] == ["alpha", "Bravo", "Charlie"]

    def test_sorting_by_asset_count_desc(self, ctx):
        service, repo = ctx
        a = _create(service, "Few")
        b = _create(service, "Many")
        repo.adjust_counts(b.collection_id, asset_delta=10)
        repo.adjust_counts(a.collection_id, asset_delta=1)
        found, _ = service.list_collections(_caller(), sort_by="asset_count")
        assert [c.name for c in found] == ["Many", "Few"]

    def test_limit_is_respected(self, ctx):
        service, _ = ctx
        for i in range(5):
            _create(service, f"C{i}")
        found, _ = service.list_collections(_caller(), limit=2)
        assert len(found) == 2


# --- API-level regression -------------------------------------------------


class TestApiLevelContract:
    """The wire contract the frontend actually consumes."""

    @pytest.fixture
    def api(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)

            import dependencies as deps
            from domain.services import CollectionsService
            from handler import app as resolver
            from infra.repositories import CollectionsRepository

            deps.TABLE_NAME = TABLE
            CollectionsService(CollectionsRepository(TABLE, TENANT)).seed_default_type(TENANT)

            def call(method, path, body=None, user_id=OWNER, query=None):
                fake_ctx = MagicMock()
                fake_ctx.tenant_id = TENANT
                fake_ctx.user_id = user_id
                fake_ctx.is_admin = False
                fake_ctx.teams = []
                fake_ctx.raw_claims = {}
                event = {
                    "httpMethod": method,
                    "path": path,
                    "resource": path,
                    "pathParameters": None,
                    "queryStringParameters": query,
                    "multiValueQueryStringParameters": None,
                    "headers": {"Content-Type": "application/json"},
                    "multiValueHeaders": {},
                    "requestContext": {
                        "accountId": "1",
                        "apiId": "t",
                        "httpMethod": method,
                        "identity": {"sourceIp": "127.0.0.1"},
                        "path": path,
                        "protocol": "HTTP/1.1",
                        "requestId": "r",
                        "requestTime": "01/Jan/2026:00:00:00 +0000",
                        "requestTimeEpoch": 0,
                        "resourceId": "r",
                        "resourcePath": path,
                        "stage": "test",
                    },
                    "body": json.dumps(body) if body is not None else None,
                    "isBase64Encoded": False,
                    "stageVariables": None,
                }
                with patch.object(deps, "get_current_context", return_value=fake_ctx):
                    raw = resolver.resolve(event, MagicMock())
                return raw["statusCode"], json.loads(raw["body"]) if raw.get("body") else {}

            yield call

    def test_get_response_carries_ui_fields_and_no_acl(self, api):
        _, created = api("POST", "/collections", {"name": "X"})
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/members", {"principalId": OTHER})

        status, payload = api("GET", f"/collections/{cid}")
        assert status == 200
        data = payload["data"]
        assert data["isShared"] is True
        assert data["isFavorite"] is False
        assert data["shareCount"] == 1
        assert data["permissions"]["canDelete"] is True
        # The ACL itself is not in the payload.
        assert "sharedWithUsers" not in data
        assert "sharedWithTeams" not in data

    def test_is_shared_query_filter_works_over_the_wire(self, api):
        api("POST", "/collections", {"name": "Mine"})
        status, payload = api("GET", "/collections", query={"isShared": "false"})
        assert status == 200
        assert [c["name"] for c in payload["data"]["items"]] == ["Mine"]

        status, payload = api("GET", "/collections", query={"isShared": "true"})
        assert payload["data"]["items"] == []

    def test_search_query_filter_works_over_the_wire(self, api):
        api("POST", "/collections", {"name": "Holiday"})
        api("POST", "/collections", {"name": "Archive"})
        status, payload = api("GET", "/collections", query={"search": "holi"})
        assert status == 200
        assert [c["name"] for c in payload["data"]["items"]] == ["Holiday"]

    def test_favorites_list_carries_presentation_fields(self, api):
        _, created = api("POST", "/collections", {"name": "Fav"})
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/favorite")
        status, payload = api("GET", "/collections/favorites")
        assert status == 200
        item = payload["data"]["items"][0]
        assert item["isFavorite"] is True
        assert "sharedWithUsers" not in item

    def test_children_response_hides_acl(self, api):
        _, parent = api("POST", "/collections", {"name": "Parent"})
        pid = parent["data"]["collectionId"]
        api("POST", "/collections", {"name": "Child", "parentCollectionId": pid})
        status, payload = api("GET", f"/collections/{pid}/children")
        assert status == 200
        assert "sharedWithUsers" not in payload["data"]["items"][0]


# --- realtime -------------------------------------------------------------


class _RecordingRealtime:
    """Captures realtime envelopes so the contract can be asserted."""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    def publish_realtime(self, *, tenant_id, channels, message_type, payload, coalesce_key=None):
        self.messages.append(
            {
                "tenant_id": tenant_id,
                "channels": channels,
                "message_type": message_type,
                "payload": payload,
                "coalesce_key": coalesce_key,
            }
        )


class TestRealtimeUpdates:
    """Collections rides the platform's generalized realtime transport.

    No per-domain notifications Lambda or EventBridge rule is needed — the
    shared ``RealtimePublishRequested`` envelope is fanned out by one consumer.
    """

    @pytest.fixture
    def realtime_ctx(self):
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            from domain.services import CollectionsService
            from infra.repositories import CollectionsRepository

            repo = CollectionsRepository(TABLE, TENANT)
            realtime = _RecordingRealtime()
            service = CollectionsService(repo, None, realtime)
            service.seed_default_type(TENANT)
            yield service, realtime

    def test_adding_assets_pushes_one_coalesced_message(self, realtime_ctx):
        """A 100-asset add should refresh an open view once, not 100 times."""
        service, realtime = realtime_ctx
        collection = _create(service)
        service.add_items(
            collection.collection_id, _items([f"a-{i}" for i in range(10)]), _caller()
        )
        membership = [
            m for m in realtime.messages if m["message_type"] == "collections.membership_changed"
        ]
        assert len(membership) == 1
        assert membership[0]["payload"]["added"] == 10
        assert membership[0]["payload"]["itemCount"] == 10

    def test_removing_assets_pushes_an_update(self, realtime_ctx):
        service, realtime = realtime_ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-1", "a-2"]), _caller())
        realtime.messages.clear()
        service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        assert realtime.messages[0]["payload"]["removed"] == 1

    def test_channels_are_collection_and_tenant_scoped(self, realtime_ctx):
        service, realtime = realtime_ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller())
        channels = realtime.messages[0]["channels"]
        assert f"collections:collection:{collection.collection_id}" in channels
        assert f"collections:tenant:{TENANT}" in channels

    def test_rule_evaluation_pushes_its_own_message_type(self, realtime_ctx):
        service, realtime = realtime_ctx
        collection = _create(service, membership_type="dynamic")
        realtime.messages.clear()
        service.reconcile_rule_membership(collection.collection_id, {"a-1", "a-2"})
        evaluated = [
            m for m in realtime.messages if m["message_type"] == "collections.rule_evaluated"
        ]
        assert len(evaluated) == 1
        assert evaluated[0]["payload"]["added"] == 2

    def test_no_op_reconciliation_pushes_nothing(self, realtime_ctx):
        service, realtime = realtime_ctx
        collection = _create(service, membership_type="dynamic")
        realtime.messages.clear()
        service.reconcile_rule_membership(collection.collection_id, set())
        assert realtime.messages == []

    def test_realtime_failure_never_fails_the_write(self, realtime_ctx):
        service, _ = realtime_ctx

        class Exploding:
            def publish_realtime(self, **kwargs):
                raise RuntimeError("ws down")

        from domain.services import CollectionsService

        broken = CollectionsService(service._repo, None, Exploding())
        collection = broken.create_collection(
            name="Still works", caller=_caller(), tenant_id=TENANT
        )
        result = broken.add_items(collection.collection_id, _items(["a-1"]), _caller())
        assert result["added"]["count"] == 1

    def test_service_without_realtime_is_silent(self):
        """The realtime publisher is optional — workers may omit it."""
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            from domain.services import CollectionsService
            from infra.repositories import CollectionsRepository

            service = CollectionsService(CollectionsRepository(TABLE, TENANT))
            service.seed_default_type(TENANT)
            collection = _create(service)
            # No realtime publisher configured — must not raise.
            service.add_items(collection.collection_id, _items(["a-1"]), _caller())
