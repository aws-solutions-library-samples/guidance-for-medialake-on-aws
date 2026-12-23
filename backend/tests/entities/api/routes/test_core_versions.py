"""Core version routes and the Activity view, checked against their contracts."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from jsonschema import Draft202012Validator
from moto import mock_aws

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import create_entity_tables

CONTRACTS = Path(__file__).resolve().parents[5] / "contracts" / "entity-activity"
T = "tenant-1"


def _schema(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((CONTRACTS / f"{name}.schema.json").read_text()))


@pytest.fixture()
def repo(monkeypatch):
    import api.handler  # noqa: F401 — registers every route once
    from infra import entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        create_entity_tables(monkeypatch)
        r = repositories.EntityRepository()
        r.create(
            {"tenant_id": T, "entity_id": "e1", "name": "Old", "entity_type_id": "person"},
            ctx=make_test_ctx(),
        )
        r.update(T, "e1", {"name": "New", "aliases": ["N"]}, ctx=make_test_ctx())
        yield r


def _get(path: str, query: dict | None = None):
    from api.handler import handler

    event = {
        "httpMethod": "GET",
        "path": path,
        "headers": {},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }
    with patch(
        "routes.core_versions.get_current_context",
        return_value=MagicMock(tenant_id=T, user_id="u-1"),
    ):
        response = handler(event, MagicMock())
    return response["statusCode"], json.loads(response["body"]).get("data")


class TestVersions:
    def test_list_is_newest_first_and_conforms(self, repo):
        status, data = _get("/entities/e1/versions")
        assert status == 200
        assert data["currentVersion"] == 2
        assert [i["version"] for i in data["items"]] == [2, 1]
        _schema("core-versions").validate(data)

    def test_diff_reports_the_changed_fields_and_conforms(self, repo):
        status, data = _get("/entities/e1/versions/diff", {"from": "1", "to": "2"})
        assert status == 200
        fields = {c["field"]: c for c in data["changes"]}
        assert fields["name"] == {
            "field": "name",
            "change": "modified",
            "oldValue": "Old",
            "newValue": "New",
        }
        assert fields["aliases"]["change"] == "added"
        _schema("core-version-diff").validate(data)

    @pytest.mark.parametrize(
        "path,query,status",
        [
            ("/entities/missing/versions", None, 404),
            ("/entities/e1/versions/diff", {"from": "1", "to": "9"}, 404),
            ("/entities/e1/versions/diff", {"from": "x", "to": "2"}, 400),
            ("/entities/e1/versions/diff", {"from": "0", "to": "2"}, 400),
        ],
    )
    def test_errors(self, repo, path, query, status):
        assert _get(path, query)[0] == status


class TestActivityView:
    def test_written_rows_conform_to_the_activity_contract(self, repo, monkeypatch):
        from domain.activity import activity_view

        from shared_utilities import entity_keys as ek

        repo.create_relationship(
            T,
            relationship_id="rel-1",
            relationship_type="knows",
            source_id="asset-1",
            source_type="asset",
            target_id="e1",
            target_type="person",
            metadata={"confidence": 0.5},
            ctx=make_test_ctx(),
        )
        from infra.repositories import _table

        rows = _table().query(
            KeyConditionExpression="PK = :p AND begins_with(SK, :a)",
            ExpressionAttributeValues={":p": ek.entity_pk(T, "e1"), ":a": "ACT#"},
        )["Items"]
        assert {r["kind"] for r in rows} == {
            "entity.created",
            "entity.updated",
            "relationship.added",
        }
        validator = _schema("activity")
        for row in rows:
            validator.validate(activity_view(row))


class TestVersionInResponses:
    """Every entity read and write returns the coreVersion a client sends back."""

    def _call(self, method: str, path: str, body: dict | None = None):
        from api.handler import handler

        event = {
            "httpMethod": method,
            "path": path,
            "headers": {"content-type": "application/json"},
            "pathParameters": None,
            "queryStringParameters": None,
            "requestContext": {
                "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
                "requestId": "r",
            },
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        }
        ctx = MagicMock(tenant_id=T, user_id="u-1")
        with (
            patch("routes.update_entity.get_current_context", return_value=ctx),
        ):
            response = handler(event, MagicMock())
        return response["statusCode"], json.loads(response["body"])

    def test_patch_returns_the_new_version_and_refuses_a_stale_one(self, repo):
        status, body = self._call("PATCH", "/entities/e1", {"name": "Newer", "expectedVersion": 2})
        assert status == 200 and body["data"]["coreVersion"] == 3
        status, body = self._call("PATCH", "/entities/e1", {"name": "Lost", "expectedVersion": 2})
        assert status == 409 and body["error"]["code"] == "VERSION_CONFLICT"
