"""The item routes through a resolver: request shapes, status codes, envelopes and the lookup.

The service is the real one over moto (see ``items_support.World``); only the request context and
the service factory are replaced, because the Lambda middleware that fills them is not under test.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import GrantLevel
from routes import _runtime, by_item, manage_items

from shared_utilities import register_exception_handlers
from shared_utilities.request_context import RequestContext

from .items_support import (
    CONTRIBUTOR,
    OWNER,
    STRANGER,
    VIEWER,
    World,
    asset,
    asset_key,
    entity,
    pages,
    segment_key,
)
from .support import TENANT

C = "c1"


@pytest.fixture
def app():
    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    resolver.include_router(by_item.router)
    resolver.include_router(manage_items.router)
    return resolver


@pytest.fixture
def world(dynamodb, clock, monkeypatch):
    w = World(dynamodb, clock)
    w.create(C, grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR, VIEWER: GrantLevel.VIEWER})
    monkeypatch.setattr(_runtime, "service_for", lambda ctx: w.service)
    return w


@pytest.fixture(autouse=True)
def as_user(monkeypatch):
    def pick(user_id: str, *permissions: str) -> None:
        ctx = RequestContext(tenant_id=TENANT, user_id=user_id, permissions=list(permissions))
        monkeypatch.setattr(manage_items, "get_current_context", lambda: ctx)
        monkeypatch.setattr(by_item, "get_current_context", lambda: ctx)

    pick(OWNER)
    return pick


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


def error_code(body):
    return (body.get("error") or {}).get("code")


class TestAddAndRemove:
    def test_add_returns_per_item_results_and_the_changed_rows(self, app, world):
        status, body = call(
            app,
            "POST",
            f"/collections/{C}/items",
            {"items": [asset(), pages(), entity(), {"kind": "bogus"}]},
        )
        data = body["data"]
        assert status == 200
        assert [r["status"] for r in data["results"]] == ["added", "added", "added", "failed"]
        assert data["results"][3]["error"]["code"] == "INVALID_REF"
        assert data["summary"] == {"added": 3, "removed": 0, "skipped": 0, "failed": 1}
        assert [i["refKey"] for i in data["items"]] == [
            "ASSET#a1",
            segment_key(),
            "ENTITY#e1",
        ]
        row = data["items"][0]
        assert row["inclusions"]["manual"]["addedBy"] == OWNER
        assert row["itemVersion"] == 1 and row["present"] is True and "orderKey" in row

    def test_251_is_rejected_and_nothing_is_written(self, app, world):
        status, body = call(
            app, "POST", f"/collections/{C}/items", {"items": [asset(f"a{i}") for i in range(251)]}
        )
        assert (status, error_code(body)) == (400, "BATCH_SIZE_EXCEEDED")
        assert world.service.list_items(_owner(), C).documents == []

    def test_250_are_accepted(self, app, world):
        status, body = call(
            app, "POST", f"/collections/{C}/items", {"items": [asset(f"a{i}") for i in range(250)]}
        )
        assert status == 200 and body["data"]["summary"]["added"] == 250

    @pytest.mark.parametrize(
        "payload", [{}, {"items": "x"}, {"items": [], "extra": 1}, {"items": []}]
    )
    def test_bad_bodies_are_400(self, app, world, payload):
        status, _ = call(app, "POST", f"/collections/{C}/items", payload)
        assert status == 400

    def test_remove(self, app, world):
        call(app, "POST", f"/collections/{C}/items", {"items": [asset("a1"), asset("a2")]})
        status, body = call(
            app,
            "POST",
            f"/collections/{C}/items/remove",
            {"refKeys": [asset_key("a1"), asset_key("zz"), 7]},
        )
        data = body["data"]
        assert status == 200
        assert [r["status"] for r in data["results"]] == ["removed", "skipped", "failed"]
        assert data["results"][0]["transition"] == "removed" and "item" not in data["results"][0]
        assert data["items"] == []

    def test_remove_limit(self, app, world):
        status, body = call(
            app,
            "POST",
            f"/collections/{C}/items/remove",
            {"refKeys": [asset_key(f"a{i}") for i in range(251)]},
        )
        assert (status, error_code(body)) == (400, "BATCH_SIZE_EXCEEDED")

    def test_a_viewer_gets_403_and_a_stranger_404(self, app, world, as_user):
        as_user(VIEWER)
        status, body = call(app, "POST", f"/collections/{C}/items", {"items": [asset()]})
        assert status == 403
        as_user(STRANGER)
        status, body = call(app, "POST", f"/collections/{C}/items", {"items": [asset()]})
        assert (status, error_code(body)) == (404, "COLLECTION_NOT_FOUND")


class TestListing:
    def test_paged_list_and_excluded_list(self, app, world):
        call(app, "POST", f"/collections/{C}/items", {"items": [asset(f"a{i}") for i in range(5)]})
        status, body = call(app, "GET", f"/collections/{C}/items", query={"limit": "2"})
        assert status == 200
        assert [i["refKey"] for i in body["data"]["items"]] == [asset_key("a0"), asset_key("a1")]
        cursor = body["data"]["pagination"]["nextCursor"]
        assert cursor and body["data"]["pagination"]["hasMore"] is True
        status, body = call(
            app, "GET", f"/collections/{C}/items", query={"limit": "9", "cursor": cursor}
        )
        assert [i["refKey"] for i in body["data"]["items"]] == [
            asset_key(f"a{i}") for i in (2, 3, 4)
        ]
        assert body["data"]["pagination"]["nextCursor"] is None
        status, body = call(app, "GET", f"/collections/{C}/items/excluded")
        assert status == 200 and body["data"]["items"] == []

    def test_each_listed_item_has_its_reference_and_provenance(self, app, world):
        call(
            app,
            "POST",
            f"/collections/{C}/items",
            {"items": [asset("a1"), entity("e1"), pages("a2", 4, 9)]},
        )
        status, body = call(app, "GET", f"/collections/{C}/items")
        assert status == 200
        by_key = {i["refKey"]: i for i in body["data"]["items"]}
        assert by_key[asset_key("a1")]["ref"] == asset("a1")
        assert by_key["ENTITY#e1"]["ref"] == entity("e1")
        assert by_key[segment_key("a2", 4, 9)]["ref"] == pages("a2", 4, 9)
        assert {i["inclusions"]["manual"] for i in by_key.values()} == {True}
        assert {tuple(i["inclusions"]["ruleIds"]) for i in by_key.values()} == {()}

    def test_bad_limit_and_cursor_are_400(self, app, world):
        assert call(app, "GET", f"/collections/{C}/items", query={"limit": "x"})[0] == 400
        status, body = call(app, "GET", f"/collections/{C}/items", query={"cursor": "zzz"})
        assert (status, error_code(body)) == (400, "INVALID_PAGE_TOKEN")

    def test_a_viewer_lists(self, app, world, as_user):
        call(app, "POST", f"/collections/{C}/items", {"items": [asset()]})
        as_user(VIEWER)
        status, body = call(app, "GET", f"/collections/{C}/items")
        assert status == 200 and len(body["data"]["items"]) == 1


class TestMoveRestoreReplace:
    def put_five(self, app):
        call(app, "POST", f"/collections/{C}/items", {"items": [asset(f"a{i}") for i in range(5)]})

    def path(self, ref_key, suffix=""):
        return f"/collections/{C}/items/{quote(ref_key, safe='')}{suffix}"

    def test_reorder_with_an_encoded_ref_key(self, app, world):
        self.put_five(app)
        status, body = call(
            app,
            "PATCH",
            self.path(asset_key("a4")),
            {"after": asset_key("a0"), "before": asset_key("a1")},
        )
        assert status == 200
        assert body["data"]["results"][0]["status"] == "moved"
        assert body["data"]["items"][0]["refKey"] == asset_key("a4")
        status, body = call(app, "GET", f"/collections/{C}/items")
        assert [i["refKey"] for i in body["data"]["items"]][:3] == [
            asset_key("a0"),
            asset_key("a4"),
            asset_key("a1"),
        ]

    def test_reorder_errors(self, app, world):
        self.put_five(app)
        assert call(app, "PATCH", self.path(asset_key("a4")), {})[0] == 400
        assert (
            call(app, "PATCH", self.path(asset_key("a4")), {"after": "x", "ref": pages()})[0] == 400
        )
        status, body = call(
            app,
            "PATCH",
            self.path(asset_key("a4")),
            {"after": asset_key("a3"), "before": asset_key("a1")},
        )
        assert (status, error_code(body)) == (409, "ORDER_CONFLICT")
        status, _ = call(app, "PATCH", self.path(asset_key("none")), {"after": asset_key("a0")})
        assert status == 404

    def test_replace_a_segments_range(self, app, world):
        call(app, "POST", f"/collections/{C}/items", {"items": [pages("a1", 1, 3)]})
        status, body = call(
            app, "PATCH", self.path(segment_key("a1", 1, 3)), {"ref": pages("a1", 2, 5)}
        )
        data = body["data"]
        assert status == 200
        assert [(r["refKey"], r["status"]) for r in data["results"]] == [
            (segment_key("a1", 2, 5), "added"),
            (segment_key("a1", 1, 3), "removed"),
        ]
        assert [i["refKey"] for i in data["items"]] == [segment_key("a1", 2, 5)]

    def test_exclude_then_restore(self, app, world):
        world.items.rule_hit(
            C,
            _ref("a1"),
            rule_id="r1",
            rule_version=1,
            seq=1,
            order_key="a0",
            actor="sys",
        )
        call(app, "POST", f"/collections/{C}/items/remove", {"refKeys": [asset_key("a1")]})
        status, body = call(app, "GET", f"/collections/{C}/items/excluded")
        assert [i["refKey"] for i in body["data"]["items"]] == [asset_key("a1")]
        status, body = call(app, "POST", self.path(asset_key("a1"), "/restore"))
        assert status == 200
        assert body["data"]["results"][0]["status"] == "restored"
        assert body["data"]["items"][0]["excluded"] is False
        assert call(app, "GET", f"/collections/{C}/items/excluded")[1]["data"]["items"] == []
        assert call(app, "POST", self.path(asset_key("nope"), "/restore"))[0] == 404


class TestByItem:
    def test_lookup(self, app, world, as_user):
        world.create("other", name="Other", grants={STRANGER: GrantLevel.VIEWER})
        call(app, "POST", f"/collections/{C}/items", {"items": [asset("a1")]})
        call(app, "POST", "/collections/other/items", {"items": [asset("a1")]})
        status, body = call(app, "GET", "/collections/by-item", query={"kind": "asset", "id": "a1"})
        assert status == 200
        assert [c["collectionId"] for c in body["data"]["collections"]] == [C, "other"]
        assert body["data"]["truncated"] is False
        assert body["data"]["collections"][0]["myPermission"] == {"level": "owner"}
        as_user(STRANGER)
        _, body = call(app, "GET", "/collections/by-item", query={"kind": "asset", "id": "a1"})
        assert [c["collectionId"] for c in body["data"]["collections"]] == ["other"]

    def test_bad_query_is_400(self, app, world):
        assert call(app, "GET", "/collections/by-item", query={"kind": "asset"})[0] == 400
        assert call(app, "GET", "/collections/by-item")[0] == 400

    def test_the_literal_path_is_not_read_as_a_collection_id(self, app, world):
        # No other /collections/<id> route is registered here, so a 404 would mean by-item
        # was not matched at all; a 400 means the lookup ran.
        assert call(app, "GET", "/collections/by-item", query={"kind": "x", "id": "y"})[0] == 400


def _owner():
    from .items_support import caller

    return caller(OWNER)


def _ref(asset_id):
    from domain.models import ItemKind, ItemRef

    return ItemRef(kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}")
