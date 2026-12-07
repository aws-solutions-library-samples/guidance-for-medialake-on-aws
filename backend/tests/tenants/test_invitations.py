"""Invitation repository — invitations and accept.

Exercises the tenant-scoped invitation storage: create (7-day TTL + token
pointer), list with derived status, token lookup, revoke/accept status updates,
and the expired-past-TTL derivation.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
for _p in (_src, _tenants_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TABLE = "test-tenants-invitations"
USERS_TABLE = "test-tenants-invitations-users"


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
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


def _create_users_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE,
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


def _repo():
    from tenants.infra.repository import InvitationRepository

    return InvitationRepository(TABLE)


class TestInvitationRepository:
    @mock_aws
    def test_create_stores_tenant_record_and_token_pointer(self):
        _create_table()
        repo = _repo()
        item = repo.create_invitation("t-1", "Person@Example.com", "editor", "tok-abc", "admin-1")

        assert item["email"] == "person@example.com"  # normalized
        assert item["status"] == "pending"
        assert item["role"] == "editor"
        # Both the tenant-scoped list + the token lookup resolve it.
        assert len(repo.list_invitations("t-1")) == 1
        by_token = repo.get_by_token("tok-abc")
        assert by_token is not None
        assert by_token["tenant_id"] == "t-1"

    @mock_aws
    def test_ttl_is_seven_days(self):
        _create_table()
        repo = _repo()
        item = repo.create_invitation("t-1", "a@b.com", "viewer", "tok-1")
        created = datetime.fromisoformat(item["created_at"])
        expires = datetime.fromisoformat(item["expires_at"])
        assert 6 <= (expires - created).days <= 7
        # numeric ttl epoch is set for the DynamoDB TTL sweep
        assert item["ttl"] > int(datetime.now(UTC).timestamp())

    @mock_aws
    def test_expired_status_is_derived_before_sweep(self):
        table = _create_table()
        repo = _repo()
        repo.create_invitation("t-1", "old@b.com", "viewer", "tok-old")
        # Backdate expires_at into the past on both rows.
        past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        for key in (
            {"PK": "TENANT#t-1", "SK": "INVITE#old@b.com"},
            {"PK": "INVITE_TOKEN#tok-old", "SK": "INVITE"},
        ):
            table.update_item(
                Key=key,
                UpdateExpression="SET expires_at = :e",
                ExpressionAttributeValues={":e": past},
            )
        listed = repo.list_invitations("t-1")
        assert listed[0]["status"] == "expired"
        assert repo.get_by_token("tok-old")["status"] == "expired"

    @mock_aws
    def test_revoke_sets_status_on_both_rows(self):
        _create_table()
        repo = _repo()
        repo.create_invitation("t-1", "a@b.com", "viewer", "tok-1")
        repo.set_status("t-1", "a@b.com", "tok-1", "revoked")
        assert repo.get_invitation("t-1", "a@b.com")["status"] == "revoked"
        assert repo.get_by_token("tok-1")["status"] == "revoked"

    @mock_aws
    def test_accept_sets_accepted_at(self):
        _create_table()
        repo = _repo()
        repo.create_invitation("t-1", "a@b.com", "viewer", "tok-1")
        repo.set_status("t-1", "a@b.com", "tok-1", "accepted")
        item = repo.get_by_token("tok-1")
        assert item["status"] == "accepted"
        assert item.get("accepted_at")

    @mock_aws
    def test_unknown_token_returns_none(self):
        _create_table()
        assert _repo().get_by_token("nope") is None

    @mock_aws
    def test_list_scoped_to_tenant(self):
        _create_table()
        repo = _repo()
        repo.create_invitation("t-1", "a@b.com", "viewer", "tok-a")
        repo.create_invitation("t-2", "c@d.com", "viewer", "tok-c")
        assert len(repo.list_invitations("t-1")) == 1
        assert repo.list_invitations("t-1")[0]["email"] == "a@b.com"


class TestAcceptWritesTheListRow:
    """Accepting an invitation stores the complete users-list row in the same write."""

    @mock_aws
    def test_accept_writes_the_complete_list_row(self, monkeypatch):
        import json
        from unittest.mock import patch

        from shared_utilities.request_context import RequestContext

        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "tenants")
        _create_table()
        users = _create_users_table()
        cognito = boto3.client("cognito-idp", region_name="us-east-1")
        pool_id = cognito.create_user_pool(PoolName="p", UsernameAttributes=["email"])["UserPool"][
            "Id"
        ]
        monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)
        created = cognito.admin_create_user(
            UserPoolId=pool_id,
            Username="invitee@example.com",
            UserAttributes=[
                {"Name": "email", "Value": "invitee@example.com"},
                {"Name": "family_name", "Value": "Invitee"},
            ],
        )
        sub = next(a["Value"] for a in created["User"]["Attributes"] if a["Name"] == "sub")
        _repo().create_invitation(
            "acme", "invitee@example.com", "editor", "tok-accept-1", "admin-1"
        )

        import routes.manage_invitations as mi
        from handler import app
        from infra.repository import InvitationRepository, MemberRepository

        monkeypatch.setattr(mi, "invitation_repository", InvitationRepository(TABLE))
        monkeypatch.setattr(mi, "member_repository", MemberRepository(USERS_TABLE))
        ctx = RequestContext(
            tenant_id="", user_id=sub, request_id="r-1", email="invitee@example.com"
        )
        event = {
            "httpMethod": "POST",
            "path": "/invitations/accept",
            "resource": "/invitations/accept",
            "pathParameters": None,
            "queryStringParameters": None,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"token": "tok-accept-1"}),
            "isBase64Encoded": False,
            "requestContext": {"requestId": "r-1", "identity": {}, "stage": "test"},
        }
        with (
            patch.object(mi, "get_current_context", return_value=ctx),
            patch("shared_utilities.request_context.get_request_context", return_value=ctx),
            patch.object(mi, "publish_event"),
        ):
            response = app.resolve(event, {})

        assert response["statusCode"] in (200, 201), response.get("body")
        row = users.get_item(Key={"PK": f"USER#{sub}", "SK": "MEMBERSHIP#TENANT#acme"})["Item"]
        assert row["role"] == "editor"
        assert row["email"] == "invitee@example.com"
        assert row["family_name"] == "Invitee"
        assert row["enabled"] is True
        assert row["search_text"] == "invitee invitee@example.com"
        assert row["mirror_version"] and row["created_at"] and row["user_status"]
