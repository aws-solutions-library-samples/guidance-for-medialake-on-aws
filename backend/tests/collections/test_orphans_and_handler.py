"""Orphaned collections (list and reassign), their routes, the favorites listing and the lifecycle handler."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.errors import CollectionStateError
from domain.models import Owner, OwnerKind
from routes import admin

from shared_utilities import register_exception_handlers
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext

from . import service_support as ss
from .lifecycle_support import ADMIN, OTHER, USER, Tables, asset_ref, tenant_owner, user_owner
from .support import TABLE_NAME, TENANT


@pytest.fixture
def tables(dynamodb, clock):
    return Tables(dynamodb, clock)


@pytest.fixture
def svc(repo, searcher, depth, scheduler):
    return ss.build_service(repo, searcher, depth, scheduler)


def admin_caller():
    return ss.caller(ADMIN, admin=True)


class TestService:
    def orphans(self, tables, n=3):
        for i in range(n):
            tables.collection(f"o{i}", owner=tenant_owner())
        tables.collection("owned", owner=user_owner(USER))

    def test_lists_only_tenant_owned_collections_in_pages(self, tables, svc):
        self.orphans(tables)
        first = svc.orphaned(admin_caller(), limit=2)
        assert [r.collection.collection_id for r in first.items] == ["o0", "o1"]
        second = svc.orphaned(admin_caller(), limit=2, cursor=first.next_cursor)
        assert [r.collection.collection_id for r in second.items] == ["o2"]
        assert second.next_cursor is None

    def test_a_page_fills_itself_past_stale_index_candidates(self, tables, svc, monkeypatch):
        """Live, a 100-item page came back with 3 orphans and a cursor: the index named
        collections that are no longer tenant-owned. The page now reads on until it is full."""
        self.orphans(tables)
        real = svc._store.list_by_owner
        calls: list[tuple[int, str | None]] = []

        def stale_first(owner, *, limit, token=None):
            calls.append((limit, token))
            if len(calls) == 1:
                page = real(owner, limit=1, token=None)
                return type(page)(["owned"], "STALE")  # a candidate that is not tenant-owned
            return real(owner, limit=limit, token=None if token == "STALE" else token)

        monkeypatch.setattr(svc._store, "list_by_owner", stale_first)
        page = svc.orphaned(admin_caller(), limit=2)
        assert [r.collection.collection_id for r in page.items] == ["o0", "o1"]
        assert calls == [(2, None), (2, "STALE")]

    def test_a_long_run_of_stale_candidates_does_not_leave_the_page_sparse(
        self, tables, svc, monkeypatch
    ):
        """Twelve stale index pages (more than the old read budget of five) come first."""
        self.orphans(tables)
        real = svc._store.list_by_owner
        stale = {"n": 0}

        def mostly_stale(owner, *, limit, token=None):
            if stale["n"] < 12:
                stale["n"] += 1
                return type(real(owner, limit=1))(["owned"], "STALE")
            return real(owner, limit=limit, token=None if token == "STALE" else token)

        monkeypatch.setattr(svc._store, "list_by_owner", mostly_stale)
        page = svc.orphaned(admin_caller(), limit=3)
        assert [r.collection.collection_id for r in page.items] == ["o0", "o1", "o2"]

    def test_a_page_stops_reading_when_its_time_is_up(self, tables, svc, monkeypatch):
        from domain import services as mod

        self.orphans(tables)
        clock = iter([0.0, 100.0, 200.0, 300.0])
        monkeypatch.setattr(mod.time, "monotonic", lambda: next(clock))
        real = svc._store.list_by_owner
        monkeypatch.setattr(
            svc._store,
            "list_by_owner",
            lambda owner, *, limit, token=None: type(real(owner, limit=1))(["owned"], "MORE"),
        )
        page = svc.orphaned(admin_caller(), limit=3)
        assert page.items == [] and page.next_cursor == "MORE"

    def test_a_member_cannot_list_or_reassign(self, tables, svc):
        self.orphans(tables)
        with pytest.raises(ForbiddenError):
            svc.orphaned(ss.caller(USER))
        with pytest.raises(ForbiddenError):
            svc.reassign(ss.caller(USER), "o0", user_owner(USER))

    def test_reassign_gives_the_collection_to_a_user(self, tables, svc):
        self.orphans(tables)
        resolved = svc.reassign(admin_caller(), "o0", user_owner(USER))
        assert resolved.collection.owner == user_owner(USER)
        assert tables.collections.list_by_owner(tenant_owner()).items == ["o1", "o2"]
        row = tables.collections._table.get_item(
            Key={"PK": f"TENANT#{TENANT}#COLLECTION#o0", "SK": "META#CORE"}
        )["Item"]
        assert row["owner_change_reason"] == "reassign"

    def test_reassign_to_a_team(self, tables, svc):
        self.orphans(tables)
        team = Owner(kind=OwnerKind.TEAM, id="team-9")
        assert svc.reassign(admin_caller(), "o1", team).collection.owner == team

    def test_a_collection_with_an_owner_is_not_orphaned(self, tables, svc):
        self.orphans(tables)
        with pytest.raises(CollectionStateError) as caught:
            svc.reassign(admin_caller(), "owned", user_owner(OTHER))
        assert caught.value.error_code == "COLLECTION_NOT_ORPHANED"

    def test_a_second_reassign_loses(self, tables, svc):
        self.orphans(tables)
        svc.reassign(admin_caller(), "o0", user_owner(USER))
        with pytest.raises(CollectionStateError):
            svc.reassign(admin_caller(), "o0", user_owner(OTHER))

    def test_the_new_owner_must_be_a_user_or_a_team(self, tables, svc):
        self.orphans(tables)
        from domain.errors import CollectionValidationError

        with pytest.raises(CollectionValidationError):
            svc.reassign(admin_caller(), "o0", tenant_owner())
        with pytest.raises(CollectionValidationError):
            svc.reassign(admin_caller(), "o0", Owner(kind=OwnerKind.USER, id=" "))


# --- routes ------------------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch, svc):
    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    resolver.include_router(admin.router)
    state = {"user": ADMIN, "admin": True}

    def context():
        perms = ["collections:admin"] if state["admin"] else []
        return RequestContext(tenant_id=TENANT, user_id=state["user"], permissions=perms)

    monkeypatch.setattr(admin, "get_current_context", context)
    monkeypatch.setattr(
        admin,
        "service_for",
        lambda ctx: (svc, ss.caller(ctx.user_id, admin=bool(ctx.permissions))),
    )
    resolver.state = state
    return resolver


def call(app, method, path, body=None, query=None):
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"content-type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "pathParameters": None,
        "requestContext": {"requestId": "r1", "stage": "test", "httpMethod": method, "path": path},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }
    response = app.resolve(event, type("Ctx", (), {"function_name": "t", "aws_request_id": "r"})())
    return response["statusCode"], json.loads(response["body"] or "{}")


class TestRoutes:
    def test_orphaned_is_a_literal_not_a_collection_id(self, tables, app):
        tables.collection("o0", owner=tenant_owner())
        status, body = call(app, "GET", "/collections/orphaned", query={"limit": "10"})
        assert status == 200
        assert [c["id"] for c in body["data"]["items"]] == ["o0"]
        assert body["data"]["items"][0]["owner"] == {"kind": "tenant", "id": TENANT}

    def test_reassign(self, tables, app):
        tables.collection("o0", owner=tenant_owner())
        status, body = call(
            app, "POST", "/collections/o0/reassign", {"owner": {"kind": "user", "id": USER}}
        )
        assert status == 200 and body["data"]["owner"] == {"kind": "user", "id": USER}

    def test_a_bad_kind_is_a_400(self, tables, app):
        tables.collection("o0", owner=tenant_owner())
        status, body = call(
            app, "POST", "/collections/o0/reassign", {"owner": {"kind": "robot", "id": "x"}}
        )
        assert status == 400

    def test_a_non_admin_is_refused_by_the_service_too(self, tables, app):
        app.state.update(user=USER, admin=False)
        status, _ = call(app, "GET", "/collections/orphaned")
        assert status == 403

    def test_an_unknown_collection_is_404(self, app):
        status, _ = call(
            app, "POST", "/collections/nope/reassign", {"owner": {"kind": "user", "id": USER}}
        )
        assert status == 404


class TestRoutePermissions:
    def test_the_routes_need_the_admin_permission(self):
        auth = Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer"
        text = (auth / "route_permissions.py").read_text()
        assert '("GET", "collections/orphaned"): "collections:admin"' in text
        assert '("POST", "collections/*/reassign"): "collections:admin"' in text
        assert '"orphaned"' in (auth / "collection_authz.py").read_text()


# --- favorites listing ---------------------------------------------------------------------------


class TestFavoriteListing:
    def test_every_favorite_of_the_tenant_is_listed_without_a_user_id(self, tables, dynamodb):
        from boto3.dynamodb.conditions import Key
        from domain import keys

        tables.favorites.add(USER, "c1")
        tables.favorites.add(OTHER, "c2")
        rows = dynamodb.Table(TABLE_NAME).query(
            IndexName="by-parent",
            KeyConditionExpression=Key("parentKey").eq(keys.favorite_list_key(TENANT)),
        )["Items"]
        assert sorted(r["collection_id"] for r in rows) == ["c1", "c2"]
        assert tables.favorites.delete_all(USER) == 1
        assert [f.collection_id for f in tables.favorites.list(OTHER).items] == ["c2"]


# --- lifecycle handler ---------------------------------------------------------------------------


def _load_lifecycle():
    path = Path(__file__).resolve().parents[2] / "src/collections/workers/lifecycle/handler.py"
    spec = importlib.util.spec_from_file_location("_collections_lifecycle_handler", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sqs(message_id, detail_type, **detail):
    body = {"detail-type": detail_type, "detail": {"tenant_id": TENANT, **detail}}
    return {"messageId": message_id, "body": json.dumps(body)}


class TestLifecycleHandler:
    def test_each_record_succeeds_or_fails_on_its_own(self, tables, monkeypatch):
        module = _load_lifecycle()
        tables.collection("c1", owner=user_owner(USER))
        tables.collection("c2")
        tables.add("c2", asset_ref("a1"))
        monkeypatch.setattr(
            module, "service_factory", lambda tenant, stop: tables.service(should_stop=stop)
        )
        context = type(
            "Ctx",
            (),
            {
                "function_name": "f",
                "aws_request_id": "r",
                "memory_limit_in_mb": 128,
                "invoked_function_arn": "arn",
                "get_remaining_time_in_millis": lambda self: 900_000,
            },
        )()
        result = module.handler(
            {
                "Records": [
                    _sqs("a", "AssetPermanentlyDeleted", asset_id="a1"),
                    _sqs("b", "MemberRemoved", user_id=USER, removed_by=ADMIN),
                    _sqs("c", "EntityDeleted"),  # malformed: no entity id
                    _sqs("d", "AssetSoftDeletedToTrash", asset_id="a1"),  # ignored, acknowledged
                    {"messageId": "e", "body": "not json"},
                ]
            },
            context,
        )
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {"c", "e"}
        assert tables.item_keys("c2") == []
        assert tables.owner_of("c1") == user_owner(ADMIN)

    def test_a_service_that_runs_out_of_time_fails_its_record(self, tables, monkeypatch):
        module = _load_lifecycle()
        tables.collection("c2")
        tables.add("c2", asset_ref("a1"))
        monkeypatch.setattr(
            module, "service_factory", lambda tenant, stop: tables.service(should_stop=stop)
        )
        context = type(
            "Ctx",
            (),
            {
                "function_name": "f",
                "aws_request_id": "r",
                "memory_limit_in_mb": 128,
                "invoked_function_arn": "arn",
                "get_remaining_time_in_millis": lambda self: 1_000,
            },
        )()
        result = module.handler(
            {"Records": [_sqs("a", "AssetPermanentlyDeleted", asset_id="a1")]}, context
        )
        assert result["batchItemFailures"] == [{"itemIdentifier": "a"}]
        assert tables.item_keys("c2") == ["ASSET#a1"]
