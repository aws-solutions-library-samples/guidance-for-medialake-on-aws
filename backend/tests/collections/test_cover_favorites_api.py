"""Cover and favorite routes through the real handler, and the favorites service."""

from __future__ import annotations

import json

import pytest
from domain.favorites_service import FavoritesService
from domain.models import GranteeKind, GrantLevel
from infra.aux_repositories import FavoriteRepository
from infra.search_adapters import TableFavoriteLookup

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

from .cover_support import (
    FakeAssets,
    RecordingReclaimer,
    b64,
    cover_service,
    make_bucket,
    png,
    stored_keys,
)
from .service_support import OWNER, grant_to, make
from .support import TABLE_NAME, TENANT

MEMBER = [f"collections:{a}" for a in ("list", "read", "create", "update", "delete")]


@pytest.fixture
def s3(dynamodb):
    return make_bucket()


@pytest.fixture
def favorites_repo(dynamodb):
    return FavoriteRepository(TABLE_NAME, TENANT, dynamodb=dynamodb)


@pytest.fixture
def api(service, repo, s3, favorites_repo, monkeypatch):
    import container
    from handler import app

    covers = cover_service(repo, service, s3, FakeAssets(), RecordingReclaimer())
    favorites = FavoritesService(service, favorites_repo, tenant_id=TENANT)
    monkeypatch.setattr(container, "service_factory", lambda tenant_id: service)
    monkeypatch.setattr(container, "cover_service_factory", lambda tenant_id: covers)
    monkeypatch.setattr(container, "favorites_service_factory", lambda tenant_id: favorites)

    def call(method, path, *, body=None, query=None, user="u-owner", permissions=None, **ctx):
        set_request_context(
            RequestContext(
                tenant_id=TENANT,
                user_id=user,
                permissions=permissions if permissions is not None else MEMBER,
                **ctx,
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
        raw = response["body"]
        headers = response.get("headers") or {
            k: v[0] for k, v in (response.get("multiValueHeaders") or {}).items()
        }
        return response["statusCode"], (json.loads(raw) if raw else None), headers

    return call


@pytest.fixture
def col(service):
    return make(service)


def code(body):
    return (body.get("error") or {}).get("code")


class TestCoverRoutes:
    def test_put_an_asset_cover_answers_with_references_only(self, api, col):
        status, body, _ = api(
            "PUT",
            f"/collections/{col.collection_id}/cover/poster",
            body={"source": "asset", "assetId": "a1", "representation": "poster"},
        )
        assert status == 200
        poster = body["data"]["cover"]["poster"]
        assert poster["source"] == "asset" and poster["assetId"] == "a1"
        assert poster["setBy"] == "user:u-owner"
        assert body["data"]["cover"]["banner"] == {"source": "auto", "refs": []}

    def test_put_an_upload_then_get_the_image_redirects(self, api, col, s3):
        status, body, _ = api(
            "PUT",
            f"/collections/{col.collection_id}/cover/banner",
            body={"source": "upload", "imageBase64": b64(png()), "credit": "Photo: P"},
        )
        assert status == 200
        banner = body["data"]["cover"]["banner"]
        assert banner["hasImage"] is True and "key" not in banner
        assert len(stored_keys(s3)) == 1
        status, _, headers = api("GET", f"/collections/{col.collection_id}/cover/banner/image")
        assert status == 302
        assert "Signature" in headers["Location"] and "no-store" in headers["Cache-Control"]
        status, body, headers = api(
            "GET", f"/collections/{col.collection_id}/cover/banner/image-url"
        )
        assert status == 200
        assert "Signature" in body["data"]["url"] and body["data"]["expiresAt"].endswith("Z")
        assert "no-store" in headers["Cache-Control"]
        status, body, _ = api("GET", f"/collections/{col.collection_id}/cover/credits")
        assert status == 200
        assert body["data"]["credits"] == [
            {"slot": "banner", "source": "upload", "credit": "Photo: P"}
        ]

    def test_delete_resets_to_auto(self, api, col):
        path = f"/collections/{col.collection_id}/cover/square"
        api("PUT", path, body={"source": "asset", "assetId": "a2"})
        status, body, _ = api("DELETE", path)
        assert status == 200 and body["data"]["cover"]["square"]["source"] == "auto"

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"source": "url", "url": "x"},
            {"source": "asset"},
            {"source": "asset", "assetId": "a1", "imageBase64": "AAAA"},
            {"source": "upload", "imageBase64": "not base64!!"},
            {"source": "asset", "assetId": "a1", "extra": 1},
        ],
    )
    def test_bad_bodies_are_400(self, api, col, payload):
        status, _, _ = api("PUT", f"/collections/{col.collection_id}/cover/poster", body=payload)
        assert status == 400

    def test_a_bad_slot_is_400_and_an_unknown_asset_is_400(self, api, col):
        base = f"/collections/{col.collection_id}/cover"
        status, body, _ = api("PUT", f"{base}/hero", body={"source": "auto"})
        assert (status, code(body)) == (400, "INVALID_SLOT")
        status, body, _ = api("PUT", f"{base}/poster", body={"source": "asset", "assetId": "zz"})
        assert (status, code(body)) == (400, "ASSET_NOT_FOUND")

    def test_a_viewer_gets_403_and_a_stranger_404_and_nothing_is_stored(self, api, repo, col, s3):
        grant_to(repo, col.collection_id, "u-viewer", GrantLevel.VIEWER)
        path = f"/collections/{col.collection_id}/cover/poster"
        body = {"source": "upload", "imageBase64": b64(png())}
        assert api("PUT", path, body=body, user="u-viewer")[0] == 403
        assert api("PUT", path, body=body, user="u-stranger")[0] == 404
        assert api("DELETE", path, user="u-viewer")[0] == 403
        assert stored_keys(s3) == []

    def test_a_pipeline_sets_a_cover_under_its_service_identity(self, api, col):
        status, body, _ = api(
            "PUT",
            f"/collections/{col.collection_id}/cover/poster",
            body={"source": "asset", "assetId": "a1"},
            user="",
            permissions=[*MEMBER, "collections:admin"],
            principal_type="service",
            principal_id="pipelines-api",
        )
        assert status == 200
        assert body["data"]["cover"]["poster"]["setBy"] == "service:pipelines-api"

    def test_a_service_without_the_admin_permission_cannot_edit_someone_elses_collection(
        self, api, col
    ):
        status, _, _ = api(
            "PUT",
            f"/collections/{col.collection_id}/cover/poster",
            body={"source": "auto"},
            user="",
            principal_type="service",
            principal_id="pipelines-api",
        )
        assert status == 404

    def test_the_collection_response_carries_the_cover_shape(self, api, col):
        api(
            "PUT",
            f"/collections/{col.collection_id}/cover/poster",
            body={"source": "asset", "assetId": "a1"},
        )
        _, body, _ = api("GET", f"/collections/{col.collection_id}")
        assert body["data"]["cover"]["poster"]["assetId"] == "a1"


class TestFavoriteRoutes:
    def test_favorite_list_and_unfavorite(self, api, service):
        a, b = make(service, "A"), make(service, "B")
        for c in (a, b):
            status, body, _ = api("PUT", f"/collections/{c.collection_id}/favorite")
            assert (status, body["data"]) == (200, {"id": c.collection_id, "favorite": True})
        status, body, _ = api("GET", "/collections/favorites")
        assert status == 200
        assert {i["id"] for i in body["data"]["items"]} == {a.collection_id, b.collection_id}
        assert all(i["favorite"] is True for i in body["data"]["items"])
        status, body, _ = api("DELETE", f"/collections/{a.collection_id}/favorite")
        assert (status, body["data"]["favorite"]) == (200, False)
        _, body, _ = api("GET", "/collections/favorites")
        assert [i["id"] for i in body["data"]["items"]] == [b.collection_id]

    def test_favorites_is_a_literal_and_not_read_as_a_collection_id(self, api):
        status, body, _ = api("GET", "/collections/favorites")
        assert status == 200 and body["data"]["items"] == []

    def test_both_calls_are_idempotent(self, api, col):
        path = f"/collections/{col.collection_id}/favorite"
        assert api("PUT", path)[0] == 200 and api("PUT", path)[0] == 200
        assert api("DELETE", path)[0] == 200 and api("DELETE", path)[0] == 200

    def test_favorites_are_private_to_the_user(self, api, repo, col):
        grant_to(repo, col.collection_id, "u-other", GrantLevel.VIEWER)
        api("PUT", f"/collections/{col.collection_id}/favorite")
        _, body, _ = api("GET", "/collections/favorites", user="u-other")
        assert body["data"]["items"] == []

    def test_a_stranger_cannot_favorite_and_a_deleted_collection_is_refused(
        self, api, service, col
    ):
        assert api("PUT", f"/collections/{col.collection_id}/favorite", user="u-x")[0] == 404
        other = make(service, "Gone")
        service.delete(OWNER, other.collection_id)
        status, body, _ = api("PUT", f"/collections/{other.collection_id}/favorite")
        assert (status, code(body)) == (404, "COLLECTION_NOT_FOUND")

    def test_a_favorite_the_user_can_no_longer_read_is_not_listed_but_can_be_removed(
        self, api, repo, col
    ):
        grant_to(repo, col.collection_id, "u-other", GrantLevel.VIEWER)
        path = f"/collections/{col.collection_id}/favorite"
        assert api("PUT", path, user="u-other")[0] == 200
        repo.remove_grant(col.collection_id, GranteeKind.USER, "u-other", updated_by="u-owner")
        _, body, _ = api("GET", "/collections/favorites", user="u-other")
        assert body["data"]["items"] == []
        assert api("DELETE", path, user="u-other")[0] == 200

    def test_there_is_no_cap_and_the_list_pages(self, api, service, favorites_repo):
        ids = [make(service, f"C{n:03d}").collection_id for n in range(130)]
        for collection_id in ids:
            favorites_repo.add("u-owner", collection_id)
        seen: list[str] = []
        cursor = None
        for _ in range(10):
            query = {"limit": "50", **({"cursor": cursor} if cursor else {})}
            _, body, _ = api("GET", "/collections/favorites", query=query)
            seen.extend(i["id"] for i in body["data"]["items"])
            cursor = body["data"]["pagination"]["nextCursor"]
            if not cursor:
                break
        assert sorted(seen) == sorted(ids)

    def test_the_list_filter_reads_the_same_rows(self, api, service, favorites_repo, col):
        api("PUT", f"/collections/{col.collection_id}/favorite")
        lookup = TableFavoriteLookup(lambda tenant: favorites_repo)
        assert lookup.collection_ids(TENANT, "u-owner") == [col.collection_id]
