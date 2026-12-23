"""The collection routes, the caller builder, the response shape and the OpenSearch adapters."""

from __future__ import annotations

import json

import pytest
from domain.models import GrantLevel

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

from .service_support import OWNER, caller, grant_to
from .support import TENANT

#: Everything a member may do on collections, without the tenant-admin permission.
MEMBER_PERMISSIONS = [f"collections:{a}" for a in ("list", "read", "create", "update", "delete")]


@pytest.fixture
def api(service, monkeypatch):
    import container
    from handler import app

    monkeypatch.setattr(container, "service_factory", lambda tenant_id: service)

    def call(method, path, *, body=None, query=None, user="u-owner", permissions=None, teams=()):
        set_request_context(
            RequestContext(
                tenant_id=TENANT,
                user_id=user,
                permissions=permissions if permissions is not None else MEMBER_PERMISSIONS,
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


class TestRoutes:
    def test_create_get_and_shape(self, api):
        made = create(api, description="d", typeId="open", metadata={"snake_key": 1})
        assert made["id"] and made["version"] == 1
        assert made["myPermission"] == {
            "level": "owner",
            "sourceId": None,
            "inherited": False,
            "canDelete": True,
        }
        assert made["metadata"] == {"snake_key": 1}  # opaque data keeps its keys
        assert made["counts"] == {
            "itemCount": None,
            "subCollectionCount": None,
            "subtreeItemCount": None,
            "subtreeCollectionCount": None,
            "asOf": None,
        }
        assert "grants" not in made and "sharedWith" not in made
        status, got = api("GET", f"/collections/{made['id']}")
        assert status == 200 and got["data"]["name"] == "Alpha"

    def test_inherited_permission_names_the_ancestor(self, api, repo):
        parent = create(api)
        child = create(api, parentId=parent["id"])
        grant_to(repo, parent["id"], "u-other", level=GrantLevel.EDITOR)
        status, got = api("GET", f"/collections/{child['id']}", user="u-other")
        assert status == 200
        assert got["data"]["myPermission"]["sourceId"] == parent["id"]
        assert got["data"]["myPermission"]["inherited"] is True
        assert got["data"]["shareCount"] == 0

    def test_not_found_for_a_stranger(self, api):
        made = create(api)
        status, body = api("GET", f"/collections/{made['id']}", user="u-other")
        assert status == 404 and body["error"]["code"] == "COLLECTION_NOT_FOUND"

    def test_patch_and_version_conflict(self, api):
        made = create(api)
        status, body = api(
            "PATCH", f"/collections/{made['id']}", body={"expectedVersion": 1, "name": "B"}
        )
        assert status == 200 and body["data"]["version"] == 2
        status, body = api(
            "PATCH", f"/collections/{made['id']}", body={"expectedVersion": 1, "name": "C"}
        )
        assert status == 409 and body["error"]["code"] == "VERSION_CONFLICT"

    def test_unknown_body_fields_are_rejected(self, api):
        status, _ = api("POST", "/collections", body={"name": "x", "sharedWith": []})
        assert status == 400

    def test_move_cycle_and_depth_codes(self, api):
        a = create(api)
        b = create(api, parentId=a["id"])
        status, body = api(
            "POST", f"/collections/{a['id']}/move", body={"parentId": b["id"], "expectedVersion": 1}
        )
        assert status == 409 and body["error"]["code"] == "HIERARCHY_CYCLE"
        status, body = api(
            "POST", f"/collections/{b['id']}/move", body={"parentId": None, "expectedVersion": 1}
        )
        assert status == 200 and body["data"]["parentId"] is None and body["data"]["path"] == []

    def test_delete_and_recover(self, api):
        a = create(api)
        child = create(api, parentId=a["id"])
        status, body = api("DELETE", f"/collections/{a['id']}")
        assert status == 200 and body["data"]["status"] == "deleted"
        assert body["data"]["deletedBy"] == "u-owner"
        status, body = api("POST", f"/collections/{child['id']}/recover")
        assert status == 409  # not deleted itself
        status, body = api("POST", f"/collections/{a['id']}/recover")
        assert status == 200 and body["data"]["status"] == "active"

    def test_recover_under_a_deleted_parent(self, api):
        a = create(api)
        b = create(api, parentId=a["id"])
        api("DELETE", f"/collections/{b['id']}")
        api("DELETE", f"/collections/{a['id']}")
        status, body = api("POST", f"/collections/{b['id']}/recover")
        assert status == 409 and body["error"]["code"] == "PARENT_DELETED"

    def test_children_ancestors_and_list(self, api, searcher):
        a = create(api, name="A")
        b = create(api, name="B", parentId=a["id"])
        c = create(api, name="C", parentId=b["id"])
        status, body = api("GET", f"/collections/{a['id']}/children")
        assert [i["id"] for i in body["data"]["items"]] == [b["id"]]
        status, body = api("GET", f"/collections/{c['id']}/ancestors")
        assert [i["id"] for i in body["data"]["items"]] == [a["id"], b["id"]]
        searcher.ids = [c["id"], "ghost", a["id"]]
        status, body = api("GET", "/collections", query={"limit": "10", "sort": "name"})
        assert status == 200
        assert [i["id"] for i in body["data"]["items"]] == [c["id"], a["id"]]

    def test_include_deleted_lists_a_deleted_collection_and_what_is_under_it(self, api, searcher):
        a = create(api, name="A")
        b = create(api, name="B", parentId=a["id"])
        assert api("DELETE", f"/collections/{a['id']}")[0] == 200
        searcher.ids = [a["id"]]

        assert api("GET", "/collections")[1]["data"]["items"] == []
        status, body = api("GET", "/collections", query={"includeDeleted": "true"})
        assert status == 200
        listed = body["data"]["items"]
        assert [(i["id"], i["status"]) for i in listed] == [(a["id"], "deleted")]
        # Only the deleted root carries when it was deleted: that is the one to recover.
        assert listed[0]["deletedAt"]

        assert api("GET", f"/collections/{a['id']}/children")[0] == 404
        status, body = api(
            "GET", f"/collections/{a['id']}/children", query={"includeDeleted": "true"}
        )
        assert status == 200
        under = body["data"]["items"]
        assert [(i["id"], i["status"]) for i in under] == [(b["id"], "deleted")]
        assert "deletedAt" not in under[0]

    def test_bad_limit_and_sort(self, api):
        assert api("GET", "/collections", query={"limit": "0"})[0] == 400
        assert api("GET", "/collections", query={"sort": "owner"})[0] == 400


class TestCallerBuilder:
    def test_tenant_admin_comes_from_the_admin_permission(self):
        from domain.access import caller_from_context

        admin = caller_from_context(
            RequestContext(tenant_id=TENANT, user_id="u", permissions=["*:*"])
        )
        plain = caller_from_context(
            RequestContext(tenant_id=TENANT, user_id="u", permissions=["collections:read"])
        )
        assert admin.is_tenant_admin and not plain.is_tenant_admin

    def test_teams_come_from_the_claim_and_all_roles_are_member(self):
        from domain.access import caller_from_context

        built = caller_from_context(
            RequestContext(tenant_id=TENANT, user_id="u", teams=["t1", "t2", ""])
        )
        assert dict(built.team_roles) == {"t1": "member", "t2": "member"}


class TestAccessRowAdapter:
    def test_grants_are_translated_to_the_rule_shape(self, service, repo):
        from domain.access import access_row

        a = service.create(OWNER, name="A").collection
        grant_to(repo, a.collection_id, "u-x", expires_at="2099-01-01T00:00:00Z")
        row = access_row(repo.get(a.collection_id))
        assert row["grants"]["users"]["u-x"] == {
            "level": "viewer",
            "expiresAt": "2099-01-01T00:00:00Z",
        }
        assert row["grants"]["tenant"] == {} and row["owner"] == {"kind": "user", "id": "u-owner"}
        assert caller("u-x")  # the builder helper used by the other suites


class FakeOpenSearch:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


class TestOpenSearchAdapters:
    def test_search_filters_by_tenant_excludes_deleted_roots_and_pages(self):
        from domain.ports import ListQuery
        from infra.search_adapters import OpenSearchCollectionSearcher

        client = FakeOpenSearch(
            [
                {"hits": {"hits": [{"fields": {"collectionId": ["gone"]}}]}},
                {
                    "hits": {
                        "hits": [
                            {"fields": {"collectionId": ["c1"]}, "sort": [5, "c1"]},
                            {"fields": {"collectionId": ["c2"]}, "sort": [4, "c2"]},
                        ]
                    }
                },
            ]
        )
        searcher = OpenSearchCollectionSearcher(client, "idx")
        hits = searcher.search(
            TENANT,
            ListQuery(root_only=True, type_id="t", owner_id="o", search="x", sort="name"),
            size=2,
            after=[3, "c0"],
        )
        assert [(h.collection_id, h.sort) for h in hits] == [("c1", (5, "c1")), ("c2", (4, "c2"))]
        sent = client.calls[1]
        assert sent["routing"] == TENANT and sent["body"]["search_after"] == [3, "c0"]
        query = sent["body"]["query"]["bool"]
        assert {"term": {"tenantId": TENANT}} in query["filter"]
        assert {"term": {"status": "active"}} in query["filter"]
        assert {"terms": {"path": ["gone"]}} in query["must_not"]
        assert {"exists": {"field": "parentId"}} in query["must_not"]
        assert sent["body"]["sort"][0] == {"name.keyword": {"order": "asc", "missing": "_last"}}
        assert "readable_by" not in json.dumps(sent["body"])

    def test_search_with_deleted_ones_asks_for_both_statuses_and_hides_no_subtree(self):
        from domain.ports import ListQuery
        from infra.search_adapters import OpenSearchCollectionSearcher

        client = FakeOpenSearch(
            [{"hits": {"hits": [{"fields": {"collectionId": ["c1"]}, "sort": ["a", "c1"]}]}}]
        )
        searcher = OpenSearchCollectionSearcher(client, "idx")
        hits = searcher.search(TENANT, ListQuery(root_only=True, include_deleted=True), size=5)
        assert [h.collection_id for h in hits] == ["c1"]
        # One query: the deleted roots are not looked up, because nothing is excluded by them.
        assert len(client.calls) == 1
        query = client.calls[0]["body"]["query"]["bool"]
        assert {"terms": {"status": ["active", "deleted"]}} in query["filter"]
        assert {"term": {"status": "active"}} not in query["filter"]
        assert query["must_not"] == [{"exists": {"field": "parentId"}}]

    def test_subtree_depth(self):
        from infra.search_adapters import OpenSearchSubtreeDepth

        client = FakeOpenSearch([{"aggregations": {"deepest": {"value": 7.0}}}])
        assert OpenSearchSubtreeDepth(client, "idx").max_path_length(TENANT, "c1") == 7
        client = FakeOpenSearch([{"aggregations": {"deepest": {"value": None}}}])
        assert OpenSearchSubtreeDepth(client, "idx").max_path_length(TENANT, "c1") is None


class TestRoutePermissions:
    """Every route of this ticket resolves to a declared permission in the authorizer table."""

    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "collections", "collections:list"),
            ("POST", "collections", "collections:create"),
            ("GET", "collections/abc", "collections:read"),
            ("PATCH", "collections/abc", "collections:update"),
            ("DELETE", "collections/abc", "collections:delete"),
            ("POST", "collections/abc/recover", "collections:delete"),
            ("POST", "collections/abc/move", "collections:update"),
            ("GET", "collections/abc/children", "collections:read"),
            ("GET", "collections/abc/ancestors", "collections:read"),
        ],
    )
    def test_declared(self, method, path, permission):
        # Load the authorizer's table by file path. Putting the authorizer's directory on
        # sys.path would leave it there for the rest of the xdist worker, and a later
        # `from handler import app` would find the authorizer's handler.py (which needs
        # cachetools) instead of the collections one.
        import importlib.util
        from pathlib import Path

        table = (
            Path(__file__).resolve().parents[2]
            / "src"
            / "auth"
            / "custom_authorizer"
            / "route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_authorizer_route_permissions", table)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert module.get_required_permission(method, path) == permission
