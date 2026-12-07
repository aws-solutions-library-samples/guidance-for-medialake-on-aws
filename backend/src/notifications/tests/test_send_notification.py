"""POST /notifications/send — one contract for every caller.

Drives the real notifications Lambda handler (middleware → route → exception
handler) against moto tables. The route writes into ANOTHER member's inbox, so
each guard is pinned: the capability, the tenant coming from the token, the
recipient being an active member of that tenant, and in-app-only links.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ["USERS_TABLE_NAME"] = "test-users"

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from utils import dynamodb as _ddb  # noqa: F401  (cache before api.handler, see sibling suites)

NOTIFICATIONS = "test-notifications"
USERS = "test-users"
TENANT = "t-1"
OTHER_TENANT = "t-2"
SENDER = "admin-1"
RECIPIENT = "member-1"


def _event(*, body, permissions="*:*", tenant=TENANT, principal_type="user"):
    authorizer = {
        "tenantId": tenant,
        "userId": SENDER,
        "principalId": SENDER if principal_type == "user" else "some-service",
        "permissions": permissions,
    }
    if principal_type != "user":
        authorizer["principalType"] = principal_type
    return {
        "httpMethod": "POST",
        "path": "/notifications/send",
        "resource": "/notifications/send",
        "headers": {},
        "multiValueHeaders": {},
        "queryStringParameters": None,
        "pathParameters": None,
        "requestContext": {
            "requestId": "test-req",
            "httpMethod": "POST",
            "path": "/notifications/send",
            "authorizer": authorizer,
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _body(**overrides):
    body = {
        "recipientUserId": RECIPIENT,
        "notificationType": "comment_mention",
        "idempotencyKey": "job-42",
        "title": "Review ready",
        "body": "Your review is ready.",
        "actionUrl": "/assets/a-1?tab=comments",
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def _tables(*, member_tenant=TENANT, status=None):
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for name in (NOTIFICATIONS, USERS):
        ddb.create_table(
            TableName=name,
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
    if member_tenant:
        from shared_utilities.membership import membership_key

        row = {**membership_key(RECIPIENT, member_tenant), "user_id": RECIPIENT}
        if status:
            row["status"] = status
        ddb.Table(USERS).put_item(Item=row)
    return ddb.Table(NOTIFICATIONS)


def _call(event):
    from api.handler import handler
    from api.routes import send_notification

    send_notification._memberships.cache_clear()
    resp = handler(event, MagicMock())
    return resp["statusCode"], json.loads(resp["body"] or "{}")


def _inbox(table, tenant=TENANT, user=RECIPIENT):
    return table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}#USER#{user}")
        & Key("SK").begins_with("NOTIF#")
    )["Items"]


@pytest.fixture(autouse=True)
def _no_realtime(monkeypatch):
    # Delivery pushes a realtime frame through EventBridge; the bus is not under
    # test here and an unset bus makes publish_realtime a no-op.
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)


class TestSendDelivers:
    @mock_aws
    def test_admin_sends_to_a_member_of_their_tenant(self):
        table = _tables()

        status, body = _call(_event(body=_body()))

        assert status == 200, body
        assert body["data"]["delivered"] is True
        assert body["data"]["duplicate"] is False
        [row] = _inbox(table)
        assert row["tenant_id"] == TENANT
        assert row["action_url"] == "/assets/a-1?tab=comments"

    @mock_aws
    def test_same_idempotency_key_is_one_notification(self):
        table = _tables()

        first = _call(_event(body=_body()))
        second = _call(_event(body=_body()))

        assert second[0] == 200
        assert second[1]["data"]["duplicate"] is True
        assert second[1]["data"]["notificationId"] == first[1]["data"]["notificationId"]
        assert len(_inbox(table)) == 1

    @mock_aws
    @pytest.mark.parametrize("principal_type", ["service", "api_key"])
    def test_any_principal_type_with_the_capability_may_send(self, principal_type):
        table = _tables()

        status, body = _call(
            _event(body=_body(), permissions="notifications:send", principal_type=principal_type)
        )

        assert status == 200, body
        assert len(_inbox(table)) == 1


class TestSendRefuses:
    @mock_aws
    @pytest.mark.parametrize(
        "permissions",
        ["notifications:list,notifications:update", "assets:read", ""],
    )
    def test_without_notifications_send(self, permissions):
        table = _tables()

        status, _ = _call(_event(body=_body(), permissions=permissions))

        assert status == 403
        assert _inbox(table) == []

    @mock_aws
    def test_tenant_in_the_body_is_rejected(self):
        table = _tables()

        status, body = _call(_event(body=_body(tenantId=OTHER_TENANT)))

        assert status == 400, body
        assert _inbox(table, tenant=OTHER_TENANT) == []

    @mock_aws
    def test_recipient_in_another_tenant_is_not_found(self):
        table = _tables(member_tenant=OTHER_TENANT)

        status, _ = _call(_event(body=_body()))

        assert status == 404
        assert _inbox(table) == []
        assert _inbox(table, tenant=OTHER_TENANT) == []

    @mock_aws
    def test_unknown_recipient_gets_the_same_answer(self):
        table = _tables(member_tenant=None)

        status, _ = _call(_event(body=_body()))

        assert status == 404
        assert _inbox(table) == []

    @mock_aws
    def test_suspended_member_is_not_found(self):
        table = _tables(status="suspended")

        status, _ = _call(_event(body=_body()))

        assert status == 404
        assert _inbox(table) == []

    @mock_aws
    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example/login",
            "javascript:alert(1)",
            "//evil.example/login",
            "/\\evil.example/login",
            "assets/a-1",
            # Surrounding whitespace is stripped by BaseRequest; an EMBEDDED
            # control character is what can split or smuggle a link.
            "/assets/a-1\n/evil",
        ],
    )
    def test_action_url_must_be_an_in_app_path(self, url):
        table = _tables()

        status, _ = _call(_event(body=_body(actionUrl=url)))

        assert status == 400
        assert _inbox(table) == []

    @mock_aws
    def test_in_app_path_with_a_colon_in_the_query_is_allowed(self):
        _tables()

        status, body = _call(_event(body=_body(actionUrl="/search?q=type:image")))

        assert status == 200, body
