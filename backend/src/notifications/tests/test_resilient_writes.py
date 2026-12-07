"""Resilient reads and existence-conditioned writes.

* ``list_notifications`` deserializes row-by-row and SKIPS an unreadable row
  instead of 400-ing the whole inbox.
* ``mark_as_read`` / ``dismiss`` condition their writes on ``attribute_exists``
  so a row deleted between the lookup and the write is NOT re-created as a
  partial "ghost" item (and the ConditionalCheckFailed is swallowed as the
  row-already-gone no-op).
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
USER = "u-1"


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


def _seed(repo, nid, read=False):
    repo.create(
        Notification(
            notification_id=nid,
            tenant_id=TENANT,
            user_id=USER,
            type=NotificationType.COMMENT_MENTION,
            title=nid,
            body="b",
            priority=NotificationPriority.NORMAL,
            read=read,
            timestamp=f"2026-01-01T00:00:{int(nid[-1]):02d}Z",
        )
    )


class TestTolerantList:
    @mock_aws
    def test_one_bad_row_does_not_fail_the_page(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")
        # A structurally-present but UNREADABLE row in the same partition: it has
        # the NOTIF# sort-key shape but is missing every required model field.
        pk = f"TENANT#{TENANT}#USER#{USER}"
        table.put_item(Item={"PK": pk, "SK": "NOTIF#2026-01-01T00:00:09Z#ghost", "garbage": True})

        result = repo.list_notifications(TENANT, USER, {"limit": 50})

        ids = {i["notification_id"] for i in result["items"]}
        assert ids == {"n-1"}, f"valid row must survive, bad row skipped: {result}"


class TestExistenceConditionedWrites:
    @mock_aws
    def test_mark_as_read_does_not_resurrect_deleted_row(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1")

        # Capture the real item, then delete it — simulating a concurrent
        # dismiss between the lookup and the write.
        pk = f"TENANT#{TENANT}#USER#{USER}"
        stale = table.query(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#")
        )["Items"][0]
        table.delete_item(Key={"PK": stale["PK"], "SK": stale["SK"]})

        # Force the repo to act on the stale lookup result.
        monkeypatch.setattr(repo, "get_notification", lambda t, u, n: stale)

        # Must NOT raise, must NOT recreate a ghost row, and reports not-found.
        assert repo.mark_as_read(TENANT, USER, "n-1") is False

        remaining = table.query(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#")
        )["Items"]
        assert remaining == [], f"deleted row must stay gone (no ghost): {remaining}"

    @mock_aws
    def test_mark_as_read_missing_id_is_noop(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        _seed(repo, "n-1", read=False)
        assert repo.get_unread_count(TENANT, USER) == 1

        # No such notification -> no write, no error, count unchanged, not found.
        assert repo.mark_as_read(TENANT, USER, "does-not-exist") is False
        assert repo.get_unread_count(TENANT, USER) == 1
