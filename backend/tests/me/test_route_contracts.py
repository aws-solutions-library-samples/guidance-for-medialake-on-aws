"""Wire-level error contracts for Me routes, through the real handler."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

TABLE = "test-me-contracts"


def _event(method: str, path: str, query=None):
    return {
        "resource": "/me/{proxy+}",
        "path": path,
        "httpMethod": method,
        "headers": {"Content-Type": "application/json"},
        "queryStringParameters": query,
        "requestContext": {
            "requestId": "r-1",
            "authorizer": {"userId": "u-1", "tenantId": "t-1", "principalType": "user"},
        },
        "body": None,
        "isBase64Encoded": False,
    }


@pytest.fixture
def handler(monkeypatch):
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import handler as me_handler
        from repository import MeRepository
        from routes import favorites

        monkeypatch.setattr(favorites, "_repository", MeRepository(TABLE))
        yield me_handler


def _call(handler, event):
    ctx = MagicMock()
    ctx.function_name, ctx.memory_limit_in_mb = "me-api", 512
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:me-api"
    ctx.aws_request_id = "req-1"
    response = handler.handler(event, ctx)
    return response["statusCode"], json.loads(response["body"]) if response["body"] else None


def test_bad_cursor_is_a_400_in_the_standard_envelope(handler):
    status, body = _call(handler, _event("GET", "/me/favorites", {"cursor": "garbage!!"}))
    assert status == 400
    assert body["error"]["code"] == "VALIDATION_ERROR"


def test_missing_favorite_is_a_404_in_the_standard_envelope(handler):
    status, body = _call(handler, _event("DELETE", "/me/favorites/asset/nope"))
    assert status == 404
    assert body["error"]["code"] == "NOT_FOUND"


def test_favorites_lookup_by_item_ids(handler):
    from routes import favorites

    favorites._repository.add_favorite("t-1", "u-1", "a-2", "asset")
    status, body = _call(
        handler, _event("GET", "/me/favorites", {"itemType": "asset", "itemIds": "a-1, a-2,,"})
    )
    assert status == 200
    assert [f["itemId"] for f in body["data"]["items"]] == ["a-2"]
    assert body["data"]["pagination"]["hasMore"] is False


@pytest.mark.parametrize(
    "query",
    [
        {"itemIds": "a-1"},  # needs itemType
        {"itemType": "asset", "itemIds": "a-1", "cursor": "x"},
        {"itemType": "asset", "itemIds": ",".join(f"a-{n}" for n in range(101))},
    ],
)
def test_favorites_lookup_rejects_bad_requests(handler, query):
    status, body = _call(handler, _event("GET", "/me/favorites", query))
    assert status == 400
    assert body["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        # Moved to the Users Lambda (identity, account, membership).
        ("GET", "/me"),
        ("PATCH", "/me"),
        ("GET", "/me/account"),
        ("POST", "/me/account/change-password"),
        ("GET", "/me/tenants"),
        ("PUT", "/me/active-tenant"),
        # Removed: nothing used them.
        ("GET", "/me/stats"),
        ("GET", "/me/search/preferences"),
        ("PUT", "/me/search/preferences"),
        ("DELETE", "/me/settings"),
        ("GET", "/me/saved-searches/s-1"),
        ("PUT", "/me/saved-searches/s-1"),
    ],
)
def test_the_me_service_serves_preferences_only(handler, method, path):
    status, _ = _call(handler, _event(method, path))
    assert status == 404


def test_only_signed_in_people_reach_me(handler):
    event = _event("GET", "/me/favorites")
    event["requestContext"]["authorizer"].update(
        {"userId": "", "principalType": "api_key", "principalId": "key-1"}
    )
    status, body = _call(handler, event)
    assert (status, body["error"]["code"]) == (403, "FORBIDDEN")
