"""POST /notifications/send — one contract for every caller.

Drives the real notifications Lambda handler (middleware → route → exception
handler) against moto tables. The route writes into ANOTHER member's inbox, so
each guard is pinned: the capability, the tenant coming from the token, the
recipients being active members of that tenant, team expansion, the recipient limit and
in-app-only links.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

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
        "recipientUserIds": [RECIPIENT],
        "notificationType": "comment_mention",
        "idempotencyKey": "job-42",
        "title": "Review ready",
        "body": "Your review is ready.",
        "actionUrl": "/assets/a-1?tab=comments",
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def _tables(*, member_tenant=TENANT, status=None, extra_members=()):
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
    from shared_utilities.membership import membership_key

    for user_id in extra_members:
        ddb.Table(USERS).put_item(Item={**membership_key(user_id, TENANT), "user_id": user_id})
    return ddb.Table(NOTIFICATIONS)


def _turn_off(table, user_id, notification_type="pipeline_message"):
    from models import NotificationPreferences, NotificationType
    from utils.dynamodb import PreferencesRepository

    prefs = NotificationPreferences.default(TENANT, user_id)
    prefs.disabled_types = [NotificationType(notification_type)]
    PreferencesRepository().save_preferences(prefs)


def _teams(mapping):
    """Stand-in for the directory lookup: team id -> member ids; unknown team -> []."""

    def lookup(tenant_id, team_id, *, source_service):
        assert tenant_id == TENANT
        return list(mapping.get(team_id, []))

    return patch("api.routes.send_notification.list_team_member_ids", side_effect=lookup)


def _outcomes(body):
    return {row["userId"]: row["outcome"] for row in body["data"]["results"]}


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
        assert _outcomes(body) == {RECIPIENT: "delivered"}
        [row] = _inbox(table)
        assert row["tenant_id"] == TENANT
        assert row["action_url"] == "/assets/a-1?tab=comments"

    @mock_aws
    def test_same_idempotency_key_is_one_notification(self):
        table = _tables()

        first = _call(_event(body=_body()))
        second = _call(_event(body=_body()))

        assert first[0] == second[0] == 200
        assert _outcomes(second[1]) == {RECIPIENT: "delivered"}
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

        status, body = _call(_event(body=_body()))

        assert status == 200
        assert _outcomes(body) == {RECIPIENT: "not_found"}
        assert _inbox(table) == []
        assert _inbox(table, tenant=OTHER_TENANT) == []

    @mock_aws
    def test_unknown_recipient_gets_the_same_answer(self):
        table = _tables(member_tenant=None)

        status, body = _call(_event(body=_body()))

        assert status == 200
        assert _outcomes(body) == {RECIPIENT: "not_found"}
        assert _inbox(table) == []

    @mock_aws
    def test_suspended_member_is_not_found(self):
        table = _tables(status="suspended")

        status, body = _call(_event(body=_body()))

        assert status == 200
        assert _outcomes(body) == {RECIPIENT: "not_found"}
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


class TestUsersAndTeams:
    @mock_aws
    def test_users_only(self):
        table = _tables(extra_members=["u2"])

        status, body = _call(_event(body=_body(recipientUserIds=[RECIPIENT, "u2"])))

        assert status == 200, body
        assert _outcomes(body) == {RECIPIENT: "delivered", "u2": "delivered"}
        assert len(_inbox(table)) == 1 and len(_inbox(table, user="u2")) == 1

    @mock_aws
    def test_teams_only(self):
        table = _tables(extra_members=["u2", "u3"])

        with _teams({"team-a": [RECIPIENT, "u2"], "team-b": ["u3"]}):
            status, body = _call(
                _event(body=_body(recipientUserIds=None, recipientTeamIds=["team-a", "team-b"]))
            )

        assert status == 200, body
        assert _outcomes(body) == {RECIPIENT: "delivered", "u2": "delivered", "u3": "delivered"}
        assert [len(_inbox(table, user=u)) for u in (RECIPIENT, "u2", "u3")] == [1, 1, 1]

    @mock_aws
    def test_a_person_in_two_teams_and_the_user_list_gets_one_send(self):
        table = _tables(extra_members=["u2"])

        with _teams({"team-a": [RECIPIENT, "u2"], "team-b": ["u2", RECIPIENT]}):
            status, body = _call(
                _event(
                    body=_body(recipientUserIds=[RECIPIENT], recipientTeamIds=["team-a", "team-b"])
                )
            )

        assert status == 200, body
        assert body["data"]["results"] == [
            {"userId": RECIPIENT, "outcome": "delivered"},
            {"userId": "u2", "outcome": "delivered"},
        ]
        assert len(_inbox(table)) == 1 and len(_inbox(table, user="u2")) == 1

    @mock_aws
    def test_an_unknown_user_id_is_not_found_and_the_rest_are_sent(self):
        table = _tables()

        status, body = _call(_event(body=_body(recipientUserIds=[RECIPIENT, "ghost"])))

        assert status == 200, body
        assert _outcomes(body) == {RECIPIENT: "delivered", "ghost": "not_found"}
        assert len(_inbox(table)) == 1

    @mock_aws
    def test_an_unknown_team_id_adds_nobody(self):
        table = _tables()

        with _teams({}):
            status, body = _call(
                _event(body=_body(recipientUserIds=[RECIPIENT], recipientTeamIds=["no-such-team"]))
            )

        assert status == 200, body
        assert _outcomes(body) == {RECIPIENT: "delivered"}
        assert len(_inbox(table)) == 1

    @mock_aws
    def test_a_person_who_turned_the_type_off_is_filtered(self):
        table = _tables(extra_members=["u2"])
        _turn_off(table, "u2")

        status, body = _call(
            _event(
                body=_body(recipientUserIds=[RECIPIENT, "u2"], notificationType="pipeline_message")
            )
        )

        assert status == 200, body
        assert _outcomes(body) == {RECIPIENT: "delivered", "u2": "filtered"}
        assert len(_inbox(table)) == 1 and _inbox(table, user="u2") == []

    @mock_aws
    def test_200_people_are_read_in_batches_not_one_get_item_each(self):
        ids = [f"u{i:03d}" for i in range(200)]
        _tables(member_tenant=None, extra_members=ids)
        from api.routes import send_notification

        send_notification._memberships.cache_clear()
        store = send_notification._memberships()
        client = store._table.meta.client
        with patch.object(client, "get_item") as get_item:
            rows = store.get_many(ids + ["ghost"], TENANT)

        assert set(rows) == set(ids)
        get_item.assert_not_called()


class TestRecipientLimit:
    @mock_aws
    def test_both_lists_empty_is_refused(self):
        table = _tables()

        for lists in (
            {"recipientUserIds": None},
            {"recipientUserIds": [], "recipientTeamIds": []},
        ):
            status, _ = _call(_event(body=_body(**lists)))
            assert status == 400
        assert _inbox(table) == []

    @mock_aws
    def test_over_max_recipients_is_a_422_and_nothing_is_sent(self):
        table = _tables(extra_members=["u2", "u3"])

        status, body = _call(
            _event(body=_body(recipientUserIds=[RECIPIENT, "u2", "u3"], maxRecipients=2))
        )

        assert status == 422, body
        assert body["error"]["code"] == "RECIPIENT_LIMIT_EXCEEDED"
        assert [len(_inbox(table, user=u)) for u in (RECIPIENT, "u2", "u3")] == [0, 0, 0]

    @mock_aws
    def test_the_limit_counts_people_after_teams_are_expanded(self):
        table = _tables(extra_members=["u2"])

        with _teams({"team-a": [RECIPIENT, "u2"]}):
            over = _call(
                _event(
                    body=_body(
                        recipientUserIds=["u3"], recipientTeamIds=["team-a"], maxRecipients=2
                    )
                )
            )
            at = _call(
                _event(
                    body=_body(
                        recipientUserIds=[RECIPIENT], recipientTeamIds=["team-a"], maxRecipients=2
                    )
                )
            )

        assert over[0] == 422
        assert at[0] == 200
        assert len(_inbox(table)) == 1

    @mock_aws
    def test_201_people_without_max_recipients_is_a_422(self):
        table = _tables()
        ids = [f"u{i:03d}" for i in range(201)]

        status, body = _call(_event(body=_body(recipientUserIds=ids)))

        assert status == 422, body
        assert body["error"]["code"] == "RECIPIENT_LIMIT_EXCEEDED"
        assert _inbox(table) == []

    @mock_aws
    @pytest.mark.parametrize("value", [0, 201])
    def test_max_recipients_outside_1_to_200_is_refused(self, value):
        _tables()

        status, _ = _call(_event(body=_body(maxRecipients=value)))

        assert status == 400

    @mock_aws
    def test_the_old_single_recipient_field_is_refused(self):
        table = _tables()

        status, _ = _call(_event(body=_body(recipientUserIds=None, recipientUserId=RECIPIENT)))

        assert status == 400
        assert _inbox(table) == []
