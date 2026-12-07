"""The MCP client callback registrar: read-modify-write, idempotent, removes only its own URLs."""

from __future__ import annotations

import copy
from unittest.mock import MagicMock

import pytest

from custom_resources.mcp_client_callbacks import handler

CURRENT = {
    "ClientId": "c1",
    "UserPoolId": "pool",
    "ClientName": "mlake-dev-mcp-claude",
    "CallbackURLs": ["https://api.example/prod/oauth/callback"],
    "AllowedOAuthFlows": ["code"],
    "RefreshTokenRotation": {"Feature": "ENABLED", "RetryGracePeriodSeconds": 0},
    "LastModifiedDate": "x",
    "CreationDate": "y",
}


@pytest.fixture
def cognito(monkeypatch):
    client = MagicMock()
    # A deep copy: one test appends to CallbackURLs, and a shallow copy shared that list
    # across tests (order-dependent failures under xdist).
    client.describe_user_pool_client.return_value = {"UserPoolClient": copy.deepcopy(CURRENT)}
    monkeypatch.setattr(handler, "cognito", client)
    return client


def _event(request, urls, old=None):
    e = {
        "RequestType": request,
        "ResourceProperties": {"UserPoolId": "pool", "ClientIds": ["c1"], "CallbackUrls": urls},
    }
    if old is not None:
        e["OldResourceProperties"] = {
            "UserPoolId": "pool",
            "ClientIds": ["c1"],
            "CallbackUrls": old,
        }
    return e


def test_create_adds_the_public_callback_and_keeps_everything_else(cognito):
    handler.handler(_event("Create", ["https://d.cloudfront.net/oauth/callback"]), None)
    kw = cognito.update_user_pool_client.call_args.kwargs
    assert kw["CallbackURLs"] == [
        "https://api.example/prod/oauth/callback",
        "https://d.cloudfront.net/oauth/callback",
    ]
    assert kw["RefreshTokenRotation"] == CURRENT["RefreshTokenRotation"]
    assert kw["AllowedOAuthFlows"] == ["code"]
    for ro in ("ClientSecret", "LastModifiedDate", "CreationDate"):
        assert ro not in kw


def test_create_is_idempotent(cognito):
    cognito.describe_user_pool_client.return_value["UserPoolClient"]["CallbackURLs"].append(
        "https://d.cloudfront.net/oauth/callback"
    )
    handler.handler(_event("Create", ["https://d.cloudfront.net/oauth/callback"]), None)
    assert (
        cognito.update_user_pool_client.call_args.kwargs["CallbackURLs"].count(
            "https://d.cloudfront.net/oauth/callback"
        )
        == 1
    )


def test_update_swaps_a_changed_domain(cognito):
    cognito.describe_user_pool_client.return_value["UserPoolClient"]["CallbackURLs"].append(
        "https://old.cloudfront.net/oauth/callback"
    )
    handler.handler(
        _event(
            "Update",
            ["https://media.example/oauth/callback"],
            old=["https://old.cloudfront.net/oauth/callback"],
        ),
        None,
    )
    assert cognito.update_user_pool_client.call_args.kwargs["CallbackURLs"] == [
        "https://api.example/prod/oauth/callback",
        "https://media.example/oauth/callback",
    ]


def test_delete_removes_only_its_own_urls(cognito):
    cognito.describe_user_pool_client.return_value["UserPoolClient"]["CallbackURLs"].append(
        "https://d.cloudfront.net/oauth/callback"
    )
    handler.handler(_event("Delete", ["https://d.cloudfront.net/oauth/callback"]), None)
    assert cognito.update_user_pool_client.call_args.kwargs["CallbackURLs"] == [
        "https://api.example/prod/oauth/callback"
    ]
