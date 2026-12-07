"""Collections API — end-to-end through the Powertools resolver.

These exercise the real routes against a real (moto) DynamoDB table, so they
cover request parsing, the camelCase wire boundary, status codes, error
rendering, and the ``/collections/favorites`` vs ``/collections/{id}`` route
ordering that a dynamic sibling would otherwise shadow.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-collections-api"
TENANT = "tenant-1"
OWNER = "user-owner"
OTHER = "user-other"

# Must be set before the route modules import (fail-fast env read).
os.environ.setdefault("COLLECTIONS_TABLE_NAME", TABLE)

_src = str(Path(__file__).resolve().parents[2] / "src")
_collections_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
for _p in (_src, _collections_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)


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


def _event(method: str, path: str, body=None, query=None):
    """Minimal API Gateway REST proxy event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "headers": {
            "Content-Type": "application/json",
            "Host": "t.execute-api.us-east-1.amazonaws.com",
        },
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


def _fake_context(user_id=OWNER, *, is_admin=False, teams=None, team_roles=""):
    ctx = MagicMock()
    ctx.tenant_id = TENANT
    ctx.user_id = user_id
    ctx.is_admin = is_admin
    ctx.teams = teams or []
    ctx.raw_claims = {"custom:team_roles": team_roles} if team_roles else {}
    return ctx


@pytest.fixture
def api():
    """The resolver app plus a helper that calls it with a patched context."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)

        # The route modules do ``from handler import app``, so the handler must
        # be imported under its top-level name — exactly as the Lambda runtime
        # loads it. Importing ``api.handler`` would create a *second* module
        # object whose ``app`` has no routes registered on it.
        import dependencies as deps
        from handler import app

        # The routes read the table name at import; keep them consistent.
        deps.TABLE_NAME = TABLE

        # Seed the default collection type so creation works.
        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        CollectionsService(CollectionsRepository(TABLE, TENANT)).seed_default_type(TENANT)

        def call(method, path, body=None, query=None, ctx=None):
            with (
                patch.object(deps, "get_current_context", return_value=ctx or _fake_context()),
                patch.object(deps, "EventBridgePublisher", _NullPublisher),
            ):
                raw = app.resolve(_event(method, path, body, query), MagicMock())
            parsed = json.loads(raw["body"]) if raw.get("body") else {}
            return raw["statusCode"], parsed

        yield call


class _NullPublisher:
    """Swallows events — EventBridge is not under test here."""

    def publish(self, event):  # noqa: ANN001, ARG002
        return None


def _create(call, name="Campaign", **body):
    body["name"] = name
    return call("POST", "/collections", body)


# --- CRUD ------------------------------------------------------------------


class TestCollectionCrud:
    def test_create_returns_201_and_camel_case(self, api):
        status, payload = _create(api, "Q4 Campaign")
        assert status == 201
        data = payload["data"]
        # Wire contract is camelCase.
        assert data["collectionId"]
        assert data["name"] == "Q4 Campaign"
        assert data["ownerId"] == OWNER
        assert data["collectionTypeId"] == "default"

    def test_create_rejects_blank_name(self, api):
        status, _ = api("POST", "/collections", {"name": ""})
        # parse_request_body normalises Pydantic errors to 400 BadRequest.
        assert status == 400

    def test_get_round_trip(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api("GET", f"/collections/{cid}")
        assert status == 200
        assert payload["data"]["collectionId"] == cid

    def test_get_unknown_returns_404(self, api):
        status, payload = api("GET", "/collections/ghost")
        assert status == 404
        assert payload["error"]["code"] == "COLLECTION_NOT_FOUND"

    def test_list_returns_envelope(self, api):
        _create(api, "A")
        _create(api, "B")
        status, payload = api("GET", "/collections")
        assert status == 200
        assert len(payload["data"]["items"]) == 2

    def test_update_changes_name(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{cid}", {"name": "Renamed"})
        assert status == 200
        assert payload["data"]["name"] == "Renamed"

    def test_cover_art_is_not_settable_through_the_generic_update(self, api):
        """``coverImageAssetId`` is gone, and its absence is asserted on purpose.

        Cover art is image bytes with an ingest policy and a supersede obligation,
        which a generic field patch cannot express — it now has its own route. The
        old field let a caller store an asset id that the card then tried to
        resolve client-side through a presigned thumbnail URL, which is why covers
        silently disappeared when the asset left the collection.
        """
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{cid}", {"coverImageAssetId": "asset-9"})
        assert status == 400
        assert "coverImageAssetId" in json.dumps(payload)

    def test_duplicate_name_conflicts(self, api):
        _create(api, "Same")
        status, payload = _create(api, "Same")
        assert status == 409
        assert payload["error"]["code"] == "NAME_CONFLICT"

    def test_delete_then_recover(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api("DELETE", f"/collections/{cid}")
        assert status == 200
        assert payload["data"]["status"] == "deleted"

        assert api("GET", f"/collections/{cid}")[0] == 404

        status, payload = api("POST", f"/collections/{cid}/recover")
        assert status == 200
        assert payload["data"]["status"] == "active"

    def test_stranger_cannot_read(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, _ = api("GET", f"/collections/{cid}", ctx=_fake_context(OTHER))
        assert status == 403

    def test_unknown_type_rejected(self, api):
        status, payload = api("POST", "/collections", {"name": "X", "collectionTypeId": "ghost"})
        assert status == 404
        assert payload["error"]["code"] == "COLLECTION_TYPE_NOT_FOUND"


# --- items ----------------------------------------------

_SEG = {
    "kind": "asset_segment",
    "assetId": "a-1",
    "extent": {
        "kind": "time_range",
        "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 3, "rate": 1}},
    },
}
_SEG_KEY = "ASEG#a-1#T#0000000002000000#0000000005000000"


def _asset(asset_id: str) -> dict:
    return {"ref": {"kind": "asset", "assetId": asset_id}}


class TestItemRoutes:
    def test_add_and_list_items(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]

        status, payload = api("POST", f"/collections/{cid}/items", _asset("a-1"))
        assert status == 201
        assert payload["data"]["added"]["count"] == 1
        assert payload["data"]["added"]["items"][0]["refKey"] == "ASSET#a-1"

        status, payload = api("GET", f"/collections/{cid}/items")
        assert status == 200
        assert [i["refKey"] for i in payload["data"]["items"]] == ["ASSET#a-1"]
        assert payload["data"]["items"][0]["ref"] == {"kind": "asset", "assetId": "a-1"}

    def test_a_segment_is_an_item_with_provenance(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api(
            "POST",
            f"/collections/{cid}/items",
            {"ref": _SEG, "provenance": [{"namespace": "shots", "version": 2, "rowId": "r-1"}]},
        )
        assert status == 201
        assert payload["data"]["added"]["items"][0]["refKey"] == _SEG_KEY
        assert payload["data"]["added"]["items"][0]["ref"] == _SEG
        # The whole asset is a different item of the same collection.
        status, payload = api("POST", f"/collections/{cid}/items", _asset("a-1"))
        assert status == 201
        status, payload = api("GET", f"/collections/{cid}/items", query={"ordered": "true"})
        assert [i["refKey"] for i in payload["data"]["items"]] == [_SEG_KEY, "ASSET#a-1"]
        assert payload["data"]["items"][0]["provenance"] == [
            {"namespace": "shots", "version": 2, "rowId": "r-1"}
        ]
        # The ref is a canonical platform ref on the wire: OTIO ``start_time`` is not
        # camel-cased (found deployed — the detail view crashed reading startTime).
        assert payload["data"]["items"][0]["ref"] == _SEG

    def test_a_location_shaped_item_is_refused(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, _ = api(
            "POST",
            f"/collections/{cid}/items",
            {"ref": {"kind": "asset", "assetId": "a-1", "uri": "s3://b/k"}},
        )
        assert status == 400

    def test_an_entity_is_refused(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, _ = api(
            "POST", f"/collections/{cid}/items", {"ref": {"kind": "entity", "entityId": "e"}}
        )
        assert status == 400

    def test_bulk_add(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api(
            "POST",
            f"/collections/{cid}/items/bulk",
            {"items": [_asset("a-1"), _asset("a-2"), _asset("a-3")]},
        )
        assert status == 200
        assert payload["data"]["added"]["count"] == 3
        positions = [i["position"] for i in payload["data"]["added"]["items"]]
        assert positions == sorted(positions) and len(set(positions)) == 3

    def test_bulk_add_over_cap_rejected(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, _ = api(
            "POST",
            f"/collections/{cid}/items/bulk",
            {"items": [_asset(f"a-{i}") for i in range(101)]},
        )
        assert status == 400  # max_length on the request model → BadRequest

    def test_remove_single_item_by_encoded_key(self, api):
        from urllib.parse import quote

        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/items", {"ref": _SEG})
        status, payload = api("DELETE", f"/collections/{cid}/items/{quote(_SEG_KEY, safe='')}")
        assert status == 200
        assert payload["data"]["removedCount"] == 1
        assert payload["data"]["removed"] == [_SEG_KEY]

    def test_bulk_remove(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/items/bulk", {"items": [_asset("a-1"), _asset("a-2")]})
        status, payload = api(
            "DELETE", f"/collections/{cid}/items/bulk", {"refKeys": ["ASSET#a-1", "ASSET#a-2"]}
        )
        assert status == 200
        assert payload["data"]["removedCount"] == 2

    def test_replace_keeps_the_position(self, api):
        from urllib.parse import quote

        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/items/bulk", {"items": [_asset("a-0"), {"ref": _SEG}]})
        wider = {
            **_SEG,
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 1, "rate": 1},
                    "duration": {"value": 5, "rate": 1},
                },
            },
        }
        status, payload = api(
            "PUT", f"/collections/{cid}/items/{quote(_SEG_KEY, safe='')}", {"ref": wider}
        )
        assert status == 200
        assert payload["data"]["refKey"] == "ASEG#a-1#T#0000000001000000#0000000006000000"
        status, payload = api("GET", f"/collections/{cid}/items", query={"ordered": "true"})
        assert [i["refKey"] for i in payload["data"]["items"]] == [
            "ASSET#a-0",
            "ASEG#a-1#T#0000000001000000#0000000006000000",
        ]

    def test_reorder_by_neighbours(self, api):
        from urllib.parse import quote

        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api(
            "POST",
            f"/collections/{cid}/items/bulk",
            {"items": [_asset("a-1"), _asset("a-2"), _asset("a-3")]},
        )
        status, payload = api(
            "POST",
            f"/collections/{cid}/items/{quote('ASSET#a-3', safe='')}/position",
            {"after": None, "before": "ASSET#a-1"},
        )
        assert status == 200
        assert [i["refKey"] for i in payload["data"]["items"]] == [
            "ASSET#a-3",
            "ASSET#a-1",
            "ASSET#a-2",
        ]

    def test_reinclude_route(self, api):
        from urllib.parse import quote

        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api(
            "POST", f"/collections/{cid}/items/{quote('ASSET#a-1', safe='')}/reinclude"
        )
        assert status == 200
        assert payload["data"]["excluded"] is False
        assert payload["data"]["refKey"] == "ASSET#a-1"


# --- members ---------------------------------------------------------------


class TestMemberRoutes:
    def test_add_and_list_members(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]

        status, payload = api(
            "POST",
            f"/collections/{cid}/members",
            {"principalId": OTHER, "permission": "editor"},
        )
        assert status == 201
        assert payload["data"]["permission"] == "editor"

        status, payload = api("GET", f"/collections/{cid}/members")
        assert status == 200
        assert [m["principalId"] for m in payload["data"]["items"]] == [OTHER]

    def test_add_team_member(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api(
            "POST",
            f"/collections/{cid}/members",
            {"principalId": "team-9", "principalType": "team", "permission": "viewer"},
        )
        assert status == 201
        assert payload["data"]["principalType"] == "team"

    def test_update_member_permission(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/members", {"principalId": OTHER})
        # The principal comes from the path; the body carries only the grant, so
        # the two cannot disagree.
        status, payload = api(
            "PUT",
            f"/collections/{cid}/members/{OTHER}",
            {"permission": "admin"},
        )
        assert status == 200
        assert payload["data"]["permission"] == "admin"
        assert payload["data"]["principalId"] == OTHER

    def test_update_member_rejects_principal_in_body(self, api):
        """A body principal would let path and payload disagree."""
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/members", {"principalId": OTHER})
        status, _ = api(
            "PUT",
            f"/collections/{cid}/members/{OTHER}",
            {"principalId": "someone-else", "permission": "admin"},
        )
        assert status == 400

    def test_remove_member(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api("POST", f"/collections/{cid}/members", {"principalId": OTHER})
        status, payload = api("DELETE", f"/collections/{cid}/members/{OTHER}")
        assert status == 200
        assert payload["data"]["removed"] is True

    def test_bad_permission_rejected(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, _ = api(
            "POST",
            f"/collections/{cid}/members",
            {"principalId": OTHER, "permission": "root"},
        )
        assert status == 400

    def test_shared_editor_cannot_delete_collection(self, api):
        """Wire-level proof that sharing never confers delete."""
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        api(
            "POST",
            f"/collections/{cid}/members",
            {"principalId": OTHER, "permission": "admin"},
        )
        status, _ = api("DELETE", f"/collections/{cid}", ctx=_fake_context(OTHER))
        assert status == 403


# --- hierarchy + favorites -------------------------------------------------


class TestHierarchyRoutes:
    def test_children_and_ancestors(self, api):
        _, parent = _create(api, "Parent")
        pid = parent["data"]["collectionId"]
        _, child = _create(api, "Child", parentCollectionId=pid)
        cid = child["data"]["collectionId"]

        status, payload = api("GET", f"/collections/{pid}/children")
        assert status == 200
        assert [c["collectionId"] for c in payload["data"]["items"]] == [cid]

        status, payload = api("GET", f"/collections/{cid}/ancestors")
        assert status == 200
        assert [c["collectionId"] for c in payload["data"]["items"]] == [pid]

    def test_move_collection(self, api):
        _, a = _create(api, "A")
        _, b = _create(api, "B")
        aid = a["data"]["collectionId"]
        bid = b["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{bid}/parent", {"parentCollectionId": aid})
        assert status == 200
        assert payload["data"]["parentCollectionId"] == aid

    def test_move_to_root(self, api):
        _, a = _create(api, "A")
        aid = a["data"]["collectionId"]
        _, b = _create(api, "B", parentCollectionId=aid)
        bid = b["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{bid}/parent", {"parentCollectionId": None})
        assert status == 200
        assert "parentCollectionId" not in payload["data"]

    def test_cycle_rejected(self, api):
        _, a = _create(api, "A")
        aid = a["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{aid}/parent", {"parentCollectionId": aid})
        assert status == 409
        assert payload["error"]["code"] == "HIERARCHY_CYCLE"


class TestFavoriteRoutes:
    def test_favorites_literal_path_is_not_shadowed(self, api):
        """``/collections/favorites`` must not resolve as ``/collections/{id}``."""
        status, payload = api("GET", "/collections/favorites")
        assert status == 200
        assert payload["data"]["items"] == []

    def test_favorite_lifecycle(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]

        assert api("POST", f"/collections/{cid}/favorite")[0] == 201
        status, payload = api("GET", "/collections/favorites")
        assert [c["collectionId"] for c in payload["data"]["items"]] == [cid]

        assert api("DELETE", f"/collections/{cid}/favorite")[0] == 200
        assert api("GET", "/collections/favorites")[1]["data"]["items"] == []


# --- rules + types ---------------------------------------------------------


class TestRuleRoutes:
    def test_create_and_list_rules(self, api):
        _, created = _create(api, membershipType="dynamic")
        cid = created["data"]["collectionId"]
        status, payload = api(
            "POST",
            f"/collections/{cid}/rules",
            {
                "name": "Marketing",
                "ruleType": "metadata",
                "conditions": [
                    {"field": "metadata.department", "operator": "equals", "value": "Marketing"}
                ],
            },
        )
        assert status == 201
        rule_id = payload["data"]["ruleId"]

        status, payload = api("GET", f"/collections/{cid}/rules")
        assert [r["ruleId"] for r in payload["data"]["items"]] == [rule_id]

    def test_semantic_rule_rejected(self, api):
        _, created = _create(api, membershipType="dynamic")
        cid = created["data"]["collectionId"]
        status, _ = api(
            "POST",
            f"/collections/{cid}/rules",
            {
                "name": "Vibes",
                "ruleType": "semantic",
                "conditions": [{"field": "x", "operator": "equals", "value": 1}],
            },
        )
        assert status == 400

    def test_delete_rule(self, api):
        _, created = _create(api, membershipType="dynamic")
        cid = created["data"]["collectionId"]
        _, rule = api(
            "POST",
            f"/collections/{cid}/rules",
            {
                "name": "R",
                "ruleType": "metadata",
                "conditions": [{"field": "a", "operator": "equals", "value": 1}],
            },
        )
        rid = rule["data"]["ruleId"]
        status, payload = api("DELETE", f"/collections/{cid}/rules/{rid}")
        assert status == 200
        assert payload["data"]["deleted"] is True


class TestCollectionTypeRoutes:
    def test_default_type_listed(self, api):
        status, payload = api("GET", "/collection-types")
        assert status == 200
        assert [t["typeId"] for t in payload["data"]["items"]] == ["default"]

    def test_create_get_update_delete_custom_type(self, api):
        status, payload = api(
            "POST",
            "/collection-types",
            {"typeId": "campaign", "name": "Campaign", "icon": "megaphone"},
        )
        assert status == 201
        assert payload["data"]["isSystem"] is False

        status, payload = api("GET", "/collection-types/campaign")
        assert status == 200 and payload["data"]["name"] == "Campaign"

        status, payload = api("PUT", "/collection-types/campaign", {"name": "Campaigns"})
        assert status == 200 and payload["data"]["name"] == "Campaigns"

        status, payload = api("DELETE", "/collection-types/campaign")
        assert status == 200 and payload["data"]["deleted"] is True

    def test_system_type_cannot_be_deleted(self, api):
        status, _ = api("DELETE", "/collection-types/default")
        assert status == 400

    def test_unknown_type_404(self, api):
        status, payload = api("GET", "/collection-types/ghost")
        assert status == 404
        assert payload["error"]["code"] == "COLLECTION_TYPE_NOT_FOUND"


# --- team ownership --------------------------------------------------------


class TestOwnershipRoutes:
    def test_transfer_to_team(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        ctx = _fake_context(OWNER, team_roles="team-9:admin")
        status, payload = api(
            "PUT", f"/collections/{cid}/team", {"targetTeamId": "team-9"}, ctx=ctx
        )
        assert status == 200
        assert payload["data"]["ownerTeamId"] == "team-9"

    def test_transfer_requires_team_membership(self, api):
        _, created = _create(api)
        cid = created["data"]["collectionId"]
        status, payload = api("PUT", f"/collections/{cid}/team", {"targetTeamId": "team-9"})
        assert status == 403
        assert payload["error"]["code"] == "NOT_TEAM_MEMBER"

    def test_team_owned_creation_via_claim(self, api):
        ctx = _fake_context(OWNER, team_roles="team-9:member")
        status, payload = api(
            "POST", "/collections", {"name": "Team owned", "ownerTeamId": "team-9"}, ctx=ctx
        )
        assert status == 201
        assert payload["data"]["ownerTeamId"] == "team-9"
        assert "ownerId" not in payload["data"]
