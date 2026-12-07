"""GET/PATCH /me in the Users Lambda: display names people can actually have, real
team names, and the active-tenant switch as a PUT."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

TABLE = "test-users-me-profile"
USER = "u-1"


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("José Álvarez", "José Álvarez"),
        ("O'Brien", "O'Brien"),
        ("Anne-Marie", "Anne-Marie"),
        ("J. R. R. Tolkien", "J. R. R. Tolkien"),
        ("李小龍", "李小龍"),
        ("Zoë", "Zoë"),
        ("  Ada   Lovelace  ", "Ada Lovelace"),
        ("Jose\u0301", "José"),  # NFC: combining accent folded into one character
        ("X", "X"),
        ("tab\tname", "tab name"),  # whitespace runs become one space
    ],
)
def test_real_names_are_accepted_and_normalized(raw, stored):
    from me_models import UpdateProfileRequest

    assert UpdateProfileRequest.model_validate({"displayName": raw}).displayName == stored


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "a" * 65,
        "Bob <script>",
        "Eve\u202eevil",  # right-to-left override
        "Zero\u200bwidth",
        "emoji 🙂",
    ],
)
def test_other_names_are_rejected(bad):
    from me_models import UpdateProfileRequest

    with pytest.raises(ValidationError):
        UpdateProfileRequest.model_validate({"displayName": bad})


def _event(method: str, path: str, *, body=None, teams: str = ""):
    authorizer = {
        "userId": USER,
        "tenantId": "t-a",
        "principalType": "user",
        "principalId": USER,
        "email": "ada@example.com",
    }
    if teams:
        authorizer["teams"] = teams
    return {
        "resource": "/me" if path == "/me" else "/me/{proxy+}",
        "path": path,
        "httpMethod": method,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {"requestId": "r-1", "authorizer": authorizer},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx():
    c = MagicMock()
    c.function_name, c.memory_limit_in_mb = "users-api", 512
    c.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:users-api"
    c.aws_request_id = "req-1"
    return c


@pytest.fixture
def users(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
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
        import handler
        from infra.self_service_repository import SelfServiceRepository
        from routes import me_profile

        repo = SelfServiceRepository(TABLE)
        monkeypatch.setattr(me_profile, "_repository", repo)
        monkeypatch.setattr(repo, "get_tenant", lambda tid: {"id": tid, "name": "Acme"})
        monkeypatch.setattr(me_profile, "get_account_facts", lambda uid: None)
        yield handler, me_profile


def _call(handler, event):
    response = handler.handler(event, _ctx())
    return response["statusCode"], json.loads(response["body"]) if response["body"] else None


def test_profile_shows_team_names(users):
    handler, me_profile = users
    names = {"team_a1b2": "Editors", "team_c3d4": "Archive Desk"}
    with patch.object(me_profile, "member_team_names", return_value=names) as lookup:
        status, body = _call(handler, _event("GET", "/me", teams="team_a1b2,team_c3d4"))
    assert status == 200
    assert body["data"]["groups"] == [
        {"id": "team_a1b2", "name": "Editors"},
        {"id": "team_c3d4", "name": "Archive Desk"},
    ]
    lookup.assert_called_once_with("t-a", USER)


def test_an_unknown_team_or_a_failed_lookup_shows_the_id(users):
    handler, me_profile = users
    with patch.object(me_profile, "member_team_names", return_value=None):
        _, body = _call(handler, _event("GET", "/me", teams="team_a1b2"))
    assert body["data"]["groups"] == [{"id": "team_a1b2", "name": "team_a1b2"}]


def test_no_teams_means_no_lookup(users):
    handler, me_profile = users
    with patch.object(me_profile, "member_team_names") as lookup:
        _, body = _call(handler, _event("GET", "/me"))
    assert body["data"]["groups"] == []
    lookup.assert_not_called()


def test_a_cognito_failure_is_not_hidden(users, monkeypatch):
    """Account facts are not invented: a failed lookup fails the request."""
    handler, me_profile = users

    def boom(_user_id):
        raise RuntimeError("cognito down")

    monkeypatch.setattr(me_profile, "get_account_facts", boom)
    with (
        patch.object(me_profile, "member_team_names", return_value={}),
        pytest.raises(RuntimeError, match="cognito down"),
    ):
        _call(handler, _event("GET", "/me"))


def test_patch_stores_the_normalized_name(users):
    handler, _ = users
    status, body = _call(handler, _event("PATCH", "/me", body={"displayName": "  José  Álvarez "}))
    assert status == 200
    assert body["data"]["displayName"] == "José Álvarez"


def test_patch_rejects_a_bad_name_with_a_field_error(users):
    handler, _ = users
    status, body = _call(handler, _event("PATCH", "/me", body={"displayName": "Eve\u202eevil"}))
    assert status == 400
    assert body["error"]["code"] == "INVALID_DISPLAY_NAME"


def test_the_switch_is_a_put(users):
    handler, _ = users
    status, _ = _call(handler, _event("POST", "/me/active-tenant", body={"tenantId": "t-a"}))
    assert status == 404


def test_team_name_client_reads_the_teams_api_as_users_service(monkeypatch):
    from infra.team_names_client import member_team_names

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example/v1")
    seen = {}

    def transport(url, headers, timeout):
        seen.update(url=url, headers=headers)
        return 200, {"data": {"items": [{"teamId": "team_1", "name": "Editors"}, {"bad": 1}]}}

    assert member_team_names("t-a", "u/1", transport=transport) == {"team_1": "Editors"}
    assert seen["url"] == "https://api.example/v1/teams?memberId=u%2F1"
    assert seen["headers"] == {"X-Source-Service": "users-service", "X-Tenant-ID": "t-a"}


@pytest.mark.parametrize("outcome", [(403, {}), (200, "garbage"), RuntimeError("timeout")])
def test_team_name_client_degrades_to_none(monkeypatch, outcome):
    from infra.team_names_client import member_team_names

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example/v1")

    def transport(url, headers, timeout):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert member_team_names("t-a", "u-1", transport=transport) is None
