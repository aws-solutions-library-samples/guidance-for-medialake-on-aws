"""Repository dismiss worker tests (WST-5).

Exercises the notifications table with moto to verify:
- hard delete by default (row gone, excluded from list/unread-count);
- soft-dismiss when Config.SOFT_DISMISS is on (row retained + dismissed,
  excluded from list/unread-count);
- the ack worker marks a notification read.
"""

from __future__ import annotations

import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import boto3
from boto3.dynamodb.conditions import Key
from moto import mock_aws

import config as config_mod
from models import Notification, NotificationPriority, NotificationType
from utils import dynamodb as ddb_mod

TABLE = "test-notifications"
TENANT = "t-1"


def _make_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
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
    return ddb.Table(TABLE)


def _seed(repo, notification_id: str, user_id: str = "u-1", read: bool = False):
    repo.create(
        Notification(
            notification_id=notification_id,
            tenant_id=TENANT,
            user_id=user_id,
            type=NotificationType.COMMENT_MENTION,
            title="t",
            body="b",
            priority=NotificationPriority.NORMAL,
            read=read,
            timestamp="2026-01-01T00:00:00Z",
        )
    )


class TestDismissSemantics:
    @mock_aws
    def test_hard_delete_default(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")

        repo.dismiss(TENANT, "u-1", "n-1")

        assert repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"] == []
        assert repo.get_unread_count(TENANT, "u-1") == 0
        raw = repo.table.query(
            KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}#USER#u-1")
            & Key("SK").begins_with("NOTIF#")
        )["Items"]
        assert raw == []  # hard delete removed the row entirely

    @mock_aws
    def test_soft_dismiss_retains_but_hides(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")

        repo.dismiss(TENANT, "u-1", "n-1")

        assert repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"] == []
        assert repo.get_unread_count(TENANT, "u-1") == 0
        raw = repo.table.query(
            KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}#USER#u-1")
            & Key("SK").begins_with("NOTIF#")
        )["Items"]
        assert len(raw) == 1
        assert raw[0]["dismissed"] is True
        assert raw[0].get("dismissed_at")

    @mock_aws
    def test_non_dismissed_rows_still_listed(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-keep")
        _seed(repo, "n-drop")

        repo.dismiss(TENANT, "u-1", "n-drop")

        ids = {
            i["notification_id"]
            for i in repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"]
        }
        assert ids == {"n-keep"}


class TestDismissAll:
    @mock_aws
    def test_dismiss_all_hard_delete(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")
        _seed(repo, "n-2")
        _seed(repo, "n-3", read=True)

        affected = repo.dismiss_all(TENANT, "u-1")

        assert affected == 3
        assert repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"] == []
        assert repo.get_unread_count(TENANT, "u-1") == 0
        raw = repo.table.query(
            KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}#USER#u-1")
            & Key("SK").begins_with("NOTIF#")
        )["Items"]
        assert raw == []  # every row hard-deleted

    @mock_aws
    def test_dismiss_all_soft(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")
        _seed(repo, "n-2")

        affected = repo.dismiss_all(TENANT, "u-1")

        assert affected == 2
        assert repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"] == []
        assert repo.get_unread_count(TENANT, "u-1") == 0
        raw = repo.table.query(
            KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}#USER#u-1")
            & Key("SK").begins_with("NOTIF#")
        )["Items"]
        assert len(raw) == 2
        assert all(r["dismissed"] is True for r in raw)

    @mock_aws
    def test_dismiss_all_is_idempotent_when_soft(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")

        first = repo.dismiss_all(TENANT, "u-1")
        second = repo.dismiss_all(TENANT, "u-1")

        assert first == 1
        assert second == 0  # already soft-dismissed rows are skipped

    @mock_aws
    def test_dismiss_all_only_affects_caller(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-mine", user_id="u-1")
        _seed(repo, "n-theirs", user_id="u-2")

        repo.dismiss_all(TENANT, "u-1")

        assert repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"] == []
        theirs = {
            i["notification_id"]
            for i in repo.list_notifications(TENANT, "u-2", {"limit": 50})["items"]
        }
        assert theirs == {"n-theirs"}


def _seed_ts(
    repo, notification_id, ts, *, user_id="u-1", read=False, ntype=NotificationType.COMMENT_MENTION
):
    repo.create(
        Notification(
            notification_id=notification_id,
            tenant_id=TENANT,
            user_id=user_id,
            type=ntype,
            title=notification_id,
            body="b",
            priority=NotificationPriority.NORMAL,
            read=read,
            timestamp=ts,
        )
    )


class TestListSummaryConsistency:
    """Regression: list + summary must agree, and dismiss/mark-read must work
    for non-newest rows (DynamoDB applies Limit before FilterExpression)."""

    @mock_aws
    def test_dismiss_works_on_non_newest_row(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        # Older target, then many newer rows so the target is beyond a Limit=1 window.
        _seed_ts(repo, "target", "2026-01-01T00:00:00Z")
        for i in range(10):
            _seed_ts(repo, f"newer-{i}", f"2026-01-01T00:01:{i:02d}Z")

        repo.dismiss(TENANT, "u-1", "target")

        ids = {
            i["notification_id"]
            for i in repo.list_notifications(TENANT, "u-1", {"limit": 50})["items"]
        }
        assert "target" not in ids  # actually dismissed despite not being newest

    @mock_aws
    def test_list_fills_page_past_dismissed_newest(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", True)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        # 3 non-dismissed OLDEST + 12 dismissed NEWEST.
        for i in range(3):
            _seed_ts(
                repo,
                f"keep-{i}",
                f"2026-01-01T00:00:{i:02d}Z",
                ntype=NotificationType.JOB_COMPLETED,
            )
        for i in range(12):
            _seed_ts(repo, f"drop-{i}", f"2026-01-01T00:05:{i:02d}Z")
            repo.dismiss(TENANT, "u-1", f"drop-{i}")

        listed = {
            i["notification_id"]
            for i in repo.list_notifications(TENANT, "u-1", {"limit": 5})["items"]
        }
        summary = repo.get_summary(TENANT, "u-1")

        # List must surface the non-dismissed rows even though the newest 12 are
        # dismissed — and summary must match (not show phantom counts).
        assert listed == {"keep-0", "keep-1", "keep-2"}
        assert summary["total"] == 3
        assert summary["by_severity"]["success"] == 3

    @mock_aws
    def test_mark_read_works_on_non_newest_row(self, monkeypatch):
        _make_table()
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed_ts(repo, "old-unread", "2026-01-01T00:00:00Z", read=False)
        for i in range(8):
            _seed_ts(repo, f"newer-{i}", f"2026-01-01T00:02:{i:02d}Z", read=True)
        assert repo.get_unread_count(TENANT, "u-1") == 1

        repo.mark_as_read(TENANT, "u-1", "old-unread")

        assert repo.get_unread_count(TENANT, "u-1") == 0
