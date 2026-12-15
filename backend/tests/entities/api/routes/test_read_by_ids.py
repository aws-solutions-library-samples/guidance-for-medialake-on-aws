"""``POST /entities/batch-get`` — read entities by id with the caller's access applied."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

T = "tenant-1"


def _ctx(*permissions: str):
    granted = set(permissions)
    return MagicMock(tenant_id=T, user_id="u-1", has_permission=lambda p: p in granted)


@pytest.fixture()
def route():
    import api.handler  # noqa: F401

    with (
        patch("routes.read_by_ids.get_current_context") as ctx,
        patch("routes.read_by_ids._repository") as repo,
        patch("routes.read_by_ids.resolve_entity_art") as art,
    ):
        ctx.return_value = _ctx("entities:read")
        repo.batch_get.return_value = {}
        art.return_value = {}
        yield ctx, repo, art


def _post(body: dict):
    from api.handler import handler

    event = {
        "httpMethod": "POST",
        "path": "/entities/batch-get",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
            "requestId": "r",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }
    response = handler(event, MagicMock())
    parsed = json.loads(response["body"])
    return response["statusCode"], parsed


def _core(entity_id: str, **overrides) -> dict:
    return {
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": f"Name {entity_id}",
        "status": "active",
        **overrides,
    }


def test_mixed_batch_types_each_id_in_request_order(route):
    _, repo, art = route
    repo.batch_get.return_value = {
        "e1": _core("e1"),
        "e2": _core("e2", status="purging"),
    }
    art.return_value = {"e1": MagicMock(thumbnail="/media/thumb/e1", asset_type="image")}

    status, body = _post({"entityIds": ["e1", "missing", "e2"]})

    assert status == 200
    results = body["data"]["results"]
    assert [r["entityId"] for r in results] == ["e1", "missing", "e2"]
    assert [r["result"] for r in results] == ["found", "not_found", "not_found"]
    found = results[0]
    assert found["entityTypeId"] == "person"
    assert found["name"] == "Name e1"
    assert found["status"] == "active"
    assert found["trashed"] is False
    assert found["thumbnail"] == "/media/thumb/e1"
    assert found["thumbnailAssetType"] == "image"
    assert "name" not in results[1] or results[1]["name"] is None


def test_trashed_entity_needs_restore_permission(route):
    ctx, repo, _ = route
    repo.batch_get.return_value = {"e1": _core("e1", status="deleted")}

    _, body = _post({"entityIds": ["e1"]})
    assert body["data"]["results"][0]["result"] == "no_access"
    assert body["data"]["results"][0].get("name") is None

    ctx.return_value = _ctx("entities:read", "entities:restore")
    _, body = _post({"entityIds": ["e1"]})
    item = body["data"]["results"][0]
    assert item["result"] == "found"
    assert item["trashed"] is True


def test_caller_without_read_learns_nothing(route):
    ctx, repo, _ = route
    ctx.return_value = _ctx()

    _, body = _post({"entityIds": ["e1", "missing"]})

    assert [r["result"] for r in body["data"]["results"]] == ["no_access", "no_access"]
    repo.batch_get.assert_not_called()


def test_duplicate_ids_are_answered_once(route):
    _, repo, _ = route
    repo.batch_get.return_value = {"e1": _core("e1")}

    _, body = _post({"entityIds": ["e1", "e1"]})

    assert [r["entityId"] for r in body["data"]["results"]] == ["e1"]


def test_limit_is_one_hundred(route):
    _, repo, _ = route
    status, _ = _post({"entityIds": [f"e{i}" for i in range(100)]})
    assert status == 200

    status, _ = _post({"entityIds": [f"e{i}" for i in range(101)]})
    assert status == 400


def test_empty_list_is_rejected(route):
    status, _ = _post({"entityIds": []})
    assert status == 400
