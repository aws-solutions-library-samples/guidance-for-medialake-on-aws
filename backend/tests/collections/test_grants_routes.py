"""The grants, ownership, picker and move-preview routes, end to end over the service."""

from __future__ import annotations

import json

import pytest
from domain.models import GrantLevel

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

from .grants_support import FakeDirectory, build_grants
from .support import TENANT

PERMISSIONS = [f"collections:{a}" for a in ("list", "read", "create", "update", "delete")] + [
    f"collections.grants:{a}" for a in ("list", "add", "remove")
]


@pytest.fixture
def api(repo, monkeypatch):
    import container
    from handler import app

    directory = FakeDirectory(
        users=[{"id": "u-1", "name": "Ana Ng", "email": "ana@example.com"}],
        teams=[{"id": "t-1", "name": "Design"}],
    )
    collections, _ = build_grants(repo)
    monkeypatch.setattr(container, "service_factory", lambda tenant_id: collections)
    monkeypatch.setattr(container, "directory_factory", lambda: directory)
    monkeypatch.setattr(container, "team_roles_factory", lambda: None)

    def call(method, path, *, body=None, query=None, user="u-owner", teams=(), permissions=None):
        set_request_context(
            RequestContext(
                tenant_id=TENANT,
                user_id=user,
                permissions=permissions if permissions is not None else PERMISSIONS,
                teams=list(teams),
            )
        )
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "headers": {"Content-Type": "application/json"},
            "queryStringParameters": query,
            "multiValueQueryStringParameters": {k: [v] for k, v in (query or {}).items()} or None,
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": {"requestId": "r", "stage": "v1", "resourcePath": path},
        }
        try:
            response = app.resolve(event, None)
        finally:
            clear_request_context()
        return response["statusCode"], json.loads(response["body"])

    return call


def create(api, **body):
    status, payload = api("POST", "/collections", body={"name": "Alpha", **body})
    assert status == 201, payload
    return payload["data"]


class TestGrantRoutes:
    def test_put_list_and_delete(self, api):
        c = create(api)
        status, body = api(
            "PUT",
            f"/collections/{c['id']}/grants/user/u-1",
            body={"level": "editor", "expiresAt": "2099-01-01T00:00:00Z"},
        )
        assert status == 200, body
        assert body["data"]["granteeId"] == "u-1" and body["data"]["grantedBy"] == "u-owner"
        status, body = api("GET", f"/collections/{c['id']}/grants")
        data = body["data"]
        assert status == 200 and data["limit"] == 100 and data["inherit"] is True
        assert [
            (i["granteeKind"], i["granteeId"], i["level"], i["inherited"]) for i in data["items"]
        ] == [("user", "u-1", "editor", False)]
        status, body = api("DELETE", f"/collections/{c['id']}/grants/user/u-1")
        assert status == 200 and body["data"]["removed"] is True
        status, body = api("DELETE", f"/collections/{c['id']}/grants/user/u-1")
        assert status == 404 and body["error"]["code"] == "GRANT_NOT_FOUND"

    def test_inherited_rows_carry_the_source(self, api):
        parent = create(api, name="Parent")
        child = create(api, name="Child", parentId=parent["id"])
        api("PUT", f"/collections/{parent['id']}/grants/user/u-1", body={"level": "viewer"})
        _, body = api("GET", f"/collections/{child['id']}/grants")
        (row,) = body["data"]["items"]
        assert row["inherited"] is True
        assert (row["sourceCollectionId"], row["sourceCollectionName"]) == (parent["id"], "Parent")

    def test_errors_map_to_their_codes(self, api):
        c = create(api)
        path = f"/collections/{c['id']}/grants"
        status, body = api("PUT", f"{path}/tenant/{TENANT}", body={"level": "admin"})
        assert status == 400 and body["error"]["code"] == "TENANT_WIDE_LEVEL_TOO_HIGH"
        status, body = api("PUT", f"{path}/user/u-1", body={"level": "viewer", "expiresAt": "x"})
        assert status == 400 and body["error"]["code"] == "INVALID_EXPIRY"
        status, _ = api("PUT", f"{path}/user/u-1", body={"level": "viewer", "extra": 1})
        assert status == 400
        status, _ = api("PUT", f"{path}/user/u-1", body={"level": "viewer"}, user="u-other")
        assert status == 404

    def test_a_viewer_lists_and_cannot_share(self, api, repo):
        from .service_support import grant_to

        c = create(api)
        grant_to(repo, c["id"], "u-viewer", GrantLevel.VIEWER)
        status, _ = api("GET", f"/collections/{c['id']}/grants", user="u-viewer")
        assert status == 200
        status, body = api(
            "PUT",
            f"/collections/{c['id']}/grants/user/u-2",
            body={"level": "viewer"},
            user="u-viewer",
        )
        assert status == 403, body


class TestOtherRoutes:
    def test_inheritance_switch(self, api):
        c = create(api)
        status, body = api("PUT", f"/collections/{c['id']}/inheritance", body={"inherit": False})
        assert status == 200 and body["data"]["inherit"] is False
        assert body["data"]["version"] == 2

    def test_owner_transfer(self, api):
        c = create(api)
        status, body = api(
            "PUT",
            f"/collections/{c['id']}/owner",
            body={"owner": {"kind": "user", "id": "u-new"}, "expectedVersion": 1},
        )
        assert status == 200, body
        assert body["data"]["owner"] == {"kind": "user", "id": "u-new"}
        assert body["data"]["myPermission"]["level"] == "none"
        status, body = api(
            "PUT",
            f"/collections/{c['id']}/owner",
            body={"owner": {"kind": "robot", "id": "x"}},
            user="u-new",
        )
        assert status == 400 and body["error"]["field"] == "owner.kind"
        status, body = api(
            "PUT",
            f"/collections/{c['id']}/owner",
            body={"owner": {"kind": "team", "id": "t-1"}},
            user="u-new",
        )
        assert status == 403 and body["error"]["code"] == "NOT_TEAM_MEMBER"

    def test_the_picker_is_a_literal_route_not_a_collection_id(self, api):
        status, body = api("GET", "/collections/shareable-principals")
        assert status == 200, body
        assert body["data"]["users"] == [
            {"id": "u-1", "name": "Ana Ng", "email": "ana@example.com"}
        ]
        assert body["data"]["teams"] == [{"id": "t-1", "name": "Design"}]
        assert body["data"]["truncated"] == {"users": False, "teams": False}
        _, body = api("GET", "/collections/shareable-principals", query={"search": "zzz"})
        assert body["data"]["users"] == []

    def test_move_preview(self, api):
        old = create(api, name="Old")
        new = create(api, name="New")
        moved = create(api, name="Moved", parentId=old["id"])
        api("PUT", f"/collections/{new['id']}/grants/user/u-1", body={"level": "viewer"})
        status, body = api(
            "GET", f"/collections/{moved['id']}/move-preview", query={"parentId": new["id"]}
        )
        assert status == 200, body
        data = body["data"]
        assert data["gained"] == {
            "count": 1,
            "items": [
                {"kind": "user", "id": "u-1", "name": "Ana Ng", "before": "none", "after": "viewer"}
            ],
        }
        assert data["lost"] == {"count": 0, "items": []} and data["tenantWide"] is None
        status, body = api("GET", f"/collections/{moved['id']}/move-preview")
        assert status == 200 and body["data"]["gained"]["count"] == 0
