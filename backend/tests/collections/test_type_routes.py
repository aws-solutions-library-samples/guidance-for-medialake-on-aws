"""The type routes and ``upgrade-type`` through the real handler, with the real services over moto."""

from __future__ import annotations

import json

import pytest
from domain.metadata_validation import MetadataValidator
from domain.types_service import TypesService
from infra.aux_repositories import TypeRepository

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

from .service_support import block_source
from .support import TABLE_NAME, TENANT
from .test_types_service import FakeUsage

ADMIN = [f"collection-types:{a}" for a in ("list", "read", "create", "update", "delete")]
MEMBER = [f"collections:{a}" for a in ("list", "read", "create", "update", "delete")]

ACTION = {
    "id": "export",
    "labelKey": "ACTIONS.EXPORT",
    "requires": "collections:read",
    "target": {"kind": "pipeline", "pipelineId": "p-1", "input": "collection"},
}


@pytest.fixture
def usage():
    return FakeUsage()


@pytest.fixture
def api(service, dynamodb, clock, usage, monkeypatch):
    import container
    from handler import app

    types = TypesService(
        TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock),
        tenant_id=TENANT,
        usage=usage,
        validator=MetadataValidator(block_source()),
    )
    monkeypatch.setattr(container, "service_factory", lambda tenant_id: service)
    monkeypatch.setattr(container, "types_service_factory", lambda tenant_id: types)

    def call(method, path, *, body=None, query=None, permissions=None, user="u-admin"):
        set_request_context(
            RequestContext(
                tenant_id=TENANT,
                user_id=user,
                permissions=permissions if permissions is not None else ADMIN + MEMBER,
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


def create_type(api, type_id="voice", **body):
    status, payload = api(
        "POST", "/collection-types", body={"typeId": type_id, "name": "Voice", **body}
    )
    assert status == 201, payload
    return payload["data"]


class TestTypeRoutes:
    def test_create_and_read_in_the_wire_shape(self, api):
        made = create_type(
            api,
            description="Clips.",
            icon="mic",
            color="violet",
            allowedItemKinds=["asset", "asset_segment"],
            allowedMediaTypes=["audio"],
            noDuplicateAssets=True,
            block={"namespace": "demo_ns", "major": 2},
            actions={"toolbar": [ACTION], "itemMenu": [], "bulkBar": []},
        )
        assert made["typeId"] == "voice" and made["version"] == 1 and "tenantId" not in made
        assert made["allowedItemKinds"] == ["asset", "asset_segment"]
        assert made["noDuplicateAssets"] is True and made["versioned"] is False
        assert made["block"] == {"namespace": "demo_ns", "major": 2}
        assert made["isSystem"] is False
        assert made["actions"]["toolbar"][0]["target"] == {
            "kind": "pipeline",
            "pipelineId": "p-1",
            "input": "collection",
        }
        status, got = api("GET", "/collection-types/voice")
        assert (status, got["data"]) == (200, made)

    def test_list_has_the_default_type_and_pages(self, api):
        create_type(api, "a", name="Alpha")  # the fixture also holds demo and open
        status, payload = api("GET", "/collection-types", query={"limit": "2"})
        assert status == 200
        first = payload["data"]["items"]
        assert [t["typeId"] for t in first] == ["a", "default"]
        assert first[1]["isSystem"] is True
        cursor = payload["data"]["pagination"]["nextCursor"]
        assert cursor
        _, rest = api("GET", "/collection-types", query={"limit": "5", "cursor": cursor})
        assert [t["typeId"] for t in rest["data"]["items"]] == ["demo", "open"]
        assert not rest["data"]["pagination"]["hasMore"]

    def test_patch_with_expected_version(self, api):
        create_type(api)
        status, updated = api(
            "PATCH", "/collection-types/voice", body={"expectedVersion": 1, "name": "Voices"}
        )
        assert (status, updated["data"]["name"], updated["data"]["version"]) == (200, "Voices", 2)
        status, payload = api(
            "PATCH", "/collection-types/voice", body={"expectedVersion": 1, "name": "Old"}
        )
        assert (status, payload["error"]["code"]) == (409, "VERSION_CONFLICT")

    def test_patch_can_remove_the_block_and_replace_actions(self, api):
        create_type(api, block={"namespace": "open_ns", "major": 1}, actions={"toolbar": [ACTION]})
        status, updated = api(
            "PATCH",
            "/collection-types/voice",
            body={"expectedVersion": 1, "block": None, "actions": {"toolbar": []}},
        )
        assert status == 200
        assert "block" not in updated["data"] and updated["data"]["actions"]["toolbar"] == []

    def test_a_system_type_cannot_change_or_go(self, api):
        status, payload = api(
            "PATCH", "/collection-types/default", body={"expectedVersion": 1, "name": "X"}
        )
        assert (status, payload["error"]["code"]) == (409, "COLLECTION_TYPE_IMMUTABLE")
        status, payload = api("DELETE", "/collection-types/default")
        assert (status, payload["error"]["code"]) == (409, "COLLECTION_TYPE_IMMUTABLE")

    def test_delete_and_the_in_use_refusal(self, api, usage):
        create_type(api)
        usage.counts["voice"] = 2
        status, payload = api("DELETE", "/collection-types/voice")
        assert (status, payload["error"]["code"]) == (409, "COLLECTION_TYPE_IN_USE")
        usage.counts["voice"] = 0
        status, payload = api("DELETE", "/collection-types/voice")
        assert (status, payload["data"]) == (200, {"typeId": "voice", "deleted": True})
        assert api("GET", "/collection-types/voice")[0] == 404

    def test_an_invalid_action_is_a_400_with_the_path(self, api):
        status, payload = api(
            "POST",
            "/collection-types",
            body={
                "typeId": "t",
                "name": "T",
                "actions": {"toolbar": [{**ACTION, "requires": "x"}]},
            },
        )
        assert status == 400
        assert payload["error"]["code"] == "INVALID_ACTION"
        assert "toolbar[0].requires" in payload["error"]["message"]

    def test_unknown_fields_and_missing_ids_are_400(self, api):
        assert api("POST", "/collection-types", body={"name": "T"})[0] == 400
        assert (
            api("POST", "/collection-types", body={"typeId": "t", "name": "T", "bogus": 1})[0]
            == 400
        )
        assert api("POST", "/collection-types", body={"typeId": "t" * 129, "name": "T"})[0] == 400

    def test_a_missing_type_is_404(self, api):
        status, payload = api("GET", "/collection-types/nope")
        assert (status, payload["error"]["code"]) == (404, "COLLECTION_TYPE_NOT_FOUND")


class TestCollectionsOfATypeRoute:
    def test_a_violating_write_is_refused_with_the_failing_paths(self, api):
        create_type(api, "demo2", name="Demo 2", block={"namespace": "demo_ns", "major": 2})
        status, payload = api(
            "POST",
            "/collections",
            body={"name": "A", "typeId": "demo2", "metadata": {"year": 1800}},
        )
        assert status == 400
        error = payload["error"]
        assert error["code"] == "METADATA_VALIDATION_FAILED"
        assert {d["path"] for d in error["details"]["errors"]} == {"year", ""}

    def test_create_with_valid_metadata_and_update(self, api):
        create_type(api, "demo2", name="Demo 2", block={"namespace": "demo_ns", "major": 2})
        status, made = api(
            "POST",
            "/collections",
            body={"name": "A", "typeId": "demo2", "metadata": {"title": "t"}},
        )
        assert (status, made["data"]["blockMajor"]) == (201, 2)
        status, payload = api(
            "PATCH",
            f"/collections/{made['data']['id']}",
            body={"expectedVersion": 1, "metadata": {"title": 5}},
        )
        assert (status, payload["error"]["code"]) == (400, "METADATA_VALIDATION_FAILED")

    def test_upgrade_type(self, api, repo):
        create_type(api, "demo2", name="Demo 2", block={"namespace": "demo_ns", "major": 2})
        _, made = api(
            "POST",
            "/collections",
            body={"name": "A", "typeId": "demo2", "metadata": {"title": "t"}},
        )
        cid = made["data"]["id"]
        repo.update(cid, expected_version=1, changes={"block_major": 1}, updated_by="x")
        status, payload = api("POST", f"/collections/{cid}/upgrade-type", body={"major": 2})
        assert status == 200
        assert (payload["data"]["blockMajor"], payload["data"]["version"]) == (2, 3)
        status, payload = api("POST", f"/collections/{cid}/upgrade-type", body={"major": 2})
        assert (status, payload["error"]["code"]) == (400, "TYPE_MAJOR_NOT_NEWER")
        assert api("POST", f"/collections/{cid}/upgrade-type", body={})[0] == 400

    def test_schema_route_returns_the_compiled_block(self, api):
        create_type(api, "demo2", name="Demo 2", block={"namespace": "demo_ns", "major": 2})
        status, payload = api("GET", "/collection-types/demo2/schema")
        assert status == 200
        data = payload["data"]
        assert (data["typeId"], data["namespace"], data["major"]) == ("demo2", "demo_ns", 2)
        assert data["schema"]["required"] == ["title"]
        # Property names inside the schema are left as written.
        assert set(data["schema"]["properties"]) == {"title", "year"}
        status, older = api("GET", "/collection-types/demo2/schema", query={"major": "1"})
        assert (status, "required" in older["data"]["schema"]) == (200, False)

    def test_schema_route_of_a_type_without_a_block(self, api):
        status, payload = api("GET", "/collection-types/default/schema")
        assert (status, payload["data"]["schema"]) == (200, None)

    def test_schema_route_refuses_a_bad_or_newer_major_and_a_missing_type(self, api):
        create_type(api, "demo2", name="Demo 2", block={"namespace": "demo_ns", "major": 2})
        assert api("GET", "/collection-types/demo2/schema", query={"major": "x"})[0] == 400
        assert api("GET", "/collection-types/demo2/schema", query={"major": "3"})[0] == 400
        assert api("GET", "/collection-types/nope/schema")[0] == 404
