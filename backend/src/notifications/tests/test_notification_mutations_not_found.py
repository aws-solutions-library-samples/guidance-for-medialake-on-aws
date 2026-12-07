"""Mark-read and dismiss say when there was nothing to change.

Both answered success for a notification the caller could not touch — another
user's, another tenant's, an unknown id, or one already dismissed — while changing
nothing. A client therefore could not tell a write that happened from one that did
not. Each case is now a 404; marking an already-read notification read again
stays a 200 (idempotent), and a repeated dismiss is a 404 (there is nothing left).

Driven through the real Lambda handler against moto, in both dismiss modes.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import boto3
import pytest
from moto import mock_aws

import config as config_mod
from models import Notification, NotificationPriority, NotificationType
from utils import dynamodb as ddb_mod

TABLE = "test-notifications"
TENANT = "t-1"
OWNER = "owner-1"
OTHER = "other-1"
NOTIFICATION = "n-1"


def _event(method: str, path: str, *, user=OWNER, tenant=TENANT, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "pathParameters": None,
        "requestContext": {
            "requestId": "test-req",
            "httpMethod": method,
            "path": path,
            "authorizer": {"tenantId": tenant, "userId": user, "principalId": user},
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": None,
        "isBase64Encoded": False,
    }


@pytest.fixture(params=[False, True], ids=["hard-dismiss", "soft-dismiss"])
def inbox(request, monkeypatch):
    monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", request.param)
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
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
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        repo.create(
            Notification(
                notification_id=NOTIFICATION,
                tenant_id=TENANT,
                user_id=OWNER,
                type=NotificationType.COMMENT_MENTION,
                title="t",
                body="b",
                priority=NotificationPriority.NORMAL,
                read=False,
                timestamp="2026-01-01T00:00:00Z",
            )
        )
        from api.handler import handler
        from api.routes import dismiss_notification, mark_read

        monkeypatch.setattr(mark_read, "notification_repo", repo)
        monkeypatch.setattr(dismiss_notification, "notification_repo", repo)

        def call(method, path, **who):
            return handler(_event(method, path, **who), MagicMock())["statusCode"]

        def seed(notification_id, timestamp):
            repo.create(
                Notification(
                    notification_id=notification_id,
                    tenant_id=TENANT,
                    user_id=OWNER,
                    type=NotificationType.COMMENT_MENTION,
                    title="t",
                    body="b",
                    priority=NotificationPriority.NORMAL,
                    read=False,
                    timestamp=timestamp,
                )
            )

        call.seed = seed

        yield call, repo


READ = f"/notifications/{NOTIFICATION}/read"
ONE = f"/notifications/{NOTIFICATION}"


class TestMarkRead:
    def test_own_notification(self, inbox):
        call, repo = inbox
        assert call("PATCH", READ) == 200
        assert repo.get_notification(TENANT, OWNER, NOTIFICATION)["read"] is True

    def test_already_read_is_still_a_success(self, inbox):
        call, _ = inbox
        assert call("PATCH", READ) == 200
        assert call("PATCH", READ) == 200

    def test_unknown_id_is_not_found(self, inbox):
        call, _ = inbox
        assert call("PATCH", "/notifications/nope/read") == 404

    def test_another_users_notification_is_not_found_and_unchanged(self, inbox):
        call, repo = inbox
        assert call("PATCH", READ, user=OTHER) == 404
        assert repo.get_notification(TENANT, OWNER, NOTIFICATION)["read"] is False

    def test_another_tenants_notification_is_not_found(self, inbox):
        call, repo = inbox
        assert call("PATCH", READ, tenant="t-2") == 404
        assert repo.get_notification(TENANT, OWNER, NOTIFICATION)["read"] is False

    def test_a_dismissed_notification_is_not_found(self, inbox):
        call, _ = inbox
        assert call("DELETE", ONE) == 204
        assert call("PATCH", READ) == 404


class TestDismiss:
    def test_own_notification(self, inbox):
        call, repo = inbox
        assert call("DELETE", ONE) == 204
        assert repo.list_notifications(TENANT, OWNER, {"limit": 50})["items"] == []

    def test_a_second_dismiss_is_not_found(self, inbox):
        call, _ = inbox
        assert call("DELETE", ONE) == 204
        assert call("DELETE", ONE) == 404

    def test_unknown_id_is_not_found(self, inbox):
        call, _ = inbox
        assert call("DELETE", "/notifications/nope") == 404

    def test_another_users_notification_is_not_found_and_kept(self, inbox):
        call, repo = inbox
        assert call("DELETE", ONE, user=OTHER) == 404
        assert len(repo.list_notifications(TENANT, OWNER, {"limit": 50})["items"]) == 1


class TestRepositoryReportsWhetherItWrote:
    def test_mark_as_read(self, inbox):
        _, repo = inbox
        assert repo.mark_as_read(TENANT, OWNER, NOTIFICATION) is True
        assert repo.mark_as_read(TENANT, OTHER, NOTIFICATION) is False

    def test_dismiss(self, inbox):
        _, repo = inbox
        assert repo.dismiss(TENANT, OTHER, NOTIFICATION) is False
        assert repo.dismiss(TENANT, OWNER, NOTIFICATION) is True
        assert repo.dismiss(TENANT, OWNER, NOTIFICATION) is False


class TestClearAllThrough:
    """Clear All commits after an undo window; ``through`` keeps a notification that
    arrived during that window out of the sweep."""

    def _ids(self, repo):
        return sorted(
            n["notification_id"]
            for n in repo.list_notifications(TENANT, OWNER, {"limit": 50})["items"]
        )

    def test_through_spares_newer_notifications(self, inbox):
        call, repo = inbox
        call.seed("n-later", "2026-01-01T00:00:05Z")
        assert call("DELETE", "/notifications", query={"through": "2026-01-01T00:00:00Z"}) == 200
        assert self._ids(repo) == ["n-later"]

    def test_through_includes_the_given_instant(self, inbox):
        call, repo = inbox
        assert call("DELETE", "/notifications", query={"through": "2026-01-01T00:00:00Z"}) == 200
        assert self._ids(repo) == []

    def test_without_through_everything_is_cleared(self, inbox):
        call, repo = inbox
        call.seed("n-later", "2026-01-01T00:00:05Z")
        assert call("DELETE", "/notifications") == 200
        assert self._ids(repo) == []

    def test_an_unparseable_through_is_a_400(self, inbox):
        call, repo = inbox
        assert call("DELETE", "/notifications", query={"through": "yesterday"}) == 400
        assert self._ids(repo) == ["n-1"]
