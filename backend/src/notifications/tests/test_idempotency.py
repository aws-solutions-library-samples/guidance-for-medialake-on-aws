"""Consumer-effect idempotency through the repository.

The notification id is a deterministic effect key over
``(tenant, source_event_id, recipient, type)`` and ``create`` writes the row plus
a ``CLAIM#`` shadow in one conditional transaction. These tests pin the
guarantees retries rely on:

* the same source event for the same recipient creates exactly one row and the
  second attempt reports ``False`` (so delivery pushes no second toast);
* the same source event for TWO recipients creates two rows (the recipient is
  part of the key);
* a hard dismiss followed by a redrive does NOT resurrect the notification —
  the claim outlives the visible row;
* ``get_notification`` resolves by id through the claim (point read), and
  resolves to ``None`` once the row is gone;
* the effect key is stable and collision-safe across component boundaries.
"""

from __future__ import annotations

import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

import config as config_mod
from models import (
    Notification,
    NotificationPriority,
    NotificationRequest,
    NotificationType,
    effect_key,
)
from utils import dynamodb as ddb_mod

TABLE = "test-notifications"
TENANT = "t-1"


def _make_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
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


def _request(recipient: str, source_event_id: str = "evt-1") -> NotificationRequest:
    return NotificationRequest(
        tenant_id=TENANT,
        recipient_user_id=recipient,
        source_event_id=source_event_id,
        source_event_time="2026-01-01T00:00:00Z",
        notification_type=NotificationType.COMMENT_MENTION,
        title="t",
        body="b",
        priority=NotificationPriority.NORMAL,
    )


def _notif_rows(table, user: str) -> list[dict]:
    pk = f"TENANT#{TENANT}#USER#{user}"
    return table.query(KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#"))[
        "Items"
    ]


class TestEffectKey:
    def test_deterministic(self):
        a = effect_key("t", "e", "u", NotificationType.JOB_FAILED)
        b = effect_key("t", "e", "u", "job_failed")
        assert a == b

    def test_recipient_is_part_of_the_key(self):
        assert effect_key("t", "e", "u1", "x") != effect_key("t", "e", "u2", "x")

    def test_component_boundaries_cannot_collide(self):
        # ("a","bc") vs ("ab","c") must differ — the separator is not in any component.
        assert effect_key("a", "bc", "u", "x") != effect_key("ab", "c", "u", "x")

    def test_missing_components_fail_closed(self):
        for bad in [("", "e", "u"), ("t", "", "u"), ("t", "e", "")]:
            with pytest.raises(ValueError):
                effect_key(*bad, "x")


class TestIdempotentCreate:
    @mock_aws
    def test_same_source_event_creates_once(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        n = Notification.from_request(_request("u-1"))

        assert repo.create(n) is True
        assert repo.create(n) is False  # retry / redrive / replay -> no-op
        assert len(_notif_rows(table, "u-1")) == 1

    @mock_aws
    def test_fan_out_to_two_recipients_creates_two_rows(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        n1 = Notification.from_request(_request("u-1"))
        n2 = Notification.from_request(_request("u-2"))
        assert n1.notification_id != n2.notification_id

        assert repo.create(n1) is True
        assert repo.create(n2) is True
        assert len(_notif_rows(table, "u-1")) == 1
        assert len(_notif_rows(table, "u-2")) == 1

    @mock_aws
    def test_hard_dismiss_then_redrive_does_not_resurrect(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        n = Notification.from_request(_request("u-1"))
        assert repo.create(n) is True

        repo.dismiss(TENANT, "u-1", n.notification_id)
        assert _notif_rows(table, "u-1") == []  # row gone

        # A late redrive of the same source event must be a no-op: the CLAIM#
        # shadow outlives the row.
        assert repo.create(n) is False
        assert _notif_rows(table, "u-1") == []

    @mock_aws
    def test_lookup_by_id_is_a_point_read_and_tracks_the_row(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        n = Notification.from_request(_request("u-1"))
        repo.create(n)

        found = repo.get_notification(TENANT, "u-1", n.notification_id)
        assert found is not None and found["notification_id"] == n.notification_id

        repo.dismiss(TENANT, "u-1", n.notification_id)
        assert repo.get_notification(TENANT, "u-1", n.notification_id) is None

    @mock_aws
    def test_different_source_events_are_distinct(self, monkeypatch):
        monkeypatch.setattr(config_mod.Config, "SOFT_DISMISS", False)
        table = _make_table()
        repo = ddb_mod.NotificationRepository(table_name=TABLE)
        assert repo.create(Notification.from_request(_request("u-1", "evt-1"))) is True
        assert repo.create(Notification.from_request(_request("u-1", "evt-2"))) is True
        assert len(_notif_rows(table, "u-1")) == 2
