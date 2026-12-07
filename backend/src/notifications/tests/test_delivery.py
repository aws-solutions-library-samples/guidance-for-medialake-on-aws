"""``delivery.deliver`` — the one in-process path every notification takes.

With the router Lambda gone, this module is what the six bridges and the
``/send`` API call. These tests run it against a real (moto) table so the
outcome semantics are pinned end to end, not mocked:

* DELIVERED persists the row and pushes a toast;
* a second identical request is DUPLICATE: no second row, NO second toast;
* a recipient who disabled the type gets FILTERED: nothing persisted, no toast;
* a realtime-only type (never persisted) still pushes a toast;
* a push failure after a successful persist is counted, not raised — the inbox is
  the record;
* a persistence failure propagates (the buffered caller retries the record).
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

import delivery
from models import (
    Notification,
    NotificationPreferences,
    NotificationPriority,
    NotificationRequest,
    NotificationType,
)
from utils import dynamodb as ddb_mod

TABLE = "test-notifications"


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


def _request(ntype=NotificationType.COMMENT_MENTION, recipient="u-1") -> NotificationRequest:
    return NotificationRequest(
        tenant_id="t-1",
        recipient_user_id=recipient,
        source_event_id="evt-1",
        source_event_time="2026-01-01T00:00:00Z",
        notification_type=ntype,
        title="t",
        body="b",
        priority=NotificationPriority.NORMAL,
    )


def _rows(table, recipient="u-1"):
    return table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#t-1#USER#{recipient}")
        & Key("SK").begins_with("NOTIF#")
    )["Items"]


@pytest.fixture(autouse=True)
def _fresh_repos():
    # Module-level repos are lazily cached; reset so each test binds to its own moto table.
    delivery._notification_repo = None
    delivery._preferences_repo = None
    yield
    delivery._notification_repo = None
    delivery._preferences_repo = None


class TestDeliver:
    @mock_aws
    def test_delivered_persists_and_pushes_once(self):
        table = _make_table()
        with patch("shared_utilities.events.publish_realtime", return_value="rt-1") as push:
            assert delivery.deliver(_request()) is delivery.DeliveryOutcome.DELIVERED
        assert len(_rows(table)) == 1
        push.assert_called_once()
        assert push.call_args.kwargs["channels"] == ["notifications:user:u-1"]
        assert push.call_args.kwargs["tenant_id"] == "t-1"  # from the request, not metadata

    @mock_aws
    def test_duplicate_persists_nothing_and_pushes_nothing(self):
        table = _make_table()
        with patch("shared_utilities.events.publish_realtime", return_value="rt-1") as push:
            assert delivery.deliver(_request()) is delivery.DeliveryOutcome.DELIVERED
            assert delivery.deliver(_request()) is delivery.DeliveryOutcome.DUPLICATE
        assert len(_rows(table)) == 1
        push.assert_called_once()  # the retry produced NO second toast

    @mock_aws
    def test_disabled_type_is_filtered(self):
        table = _make_table()
        ddb_mod.PreferencesRepository(table_name=TABLE).save_preferences(
            NotificationPreferences(
                tenant_id="t-1", user_id="u-1", disabled_types=[NotificationType.COMMENT_MENTION]
            )
        )
        with patch("shared_utilities.events.publish_realtime") as push:
            assert delivery.deliver(_request()) is delivery.DeliveryOutcome.FILTERED
        assert _rows(table) == []
        push.assert_not_called()

    @mock_aws
    def test_realtime_only_type_pushes_without_persisting(self):
        table = _make_table()
        with patch("shared_utilities.events.publish_realtime", return_value="rt-1") as push:
            outcome = delivery.deliver(_request(ntype=NotificationType.JOB_PROGRESS))
        assert outcome is delivery.DeliveryOutcome.DELIVERED
        assert _rows(table) == []  # job_progress is never persisted
        push.assert_called_once()

    @mock_aws
    def test_push_failure_after_persist_is_not_raised(self):
        table = _make_table()
        with patch("shared_utilities.events.publish_realtime", side_effect=RuntimeError("ws down")):
            assert delivery.deliver(_request()) is delivery.DeliveryOutcome.DELIVERED
        assert len(_rows(table)) == 1  # the durable record is what matters

    @mock_aws
    def test_persistence_failure_propagates(self):
        _make_table()
        with patch.object(
            ddb_mod.NotificationRepository, "create", side_effect=RuntimeError("throttled")
        ):
            with pytest.raises(RuntimeError):
                delivery.deliver(_request())

    def test_notification_id_is_the_effect_key(self):
        n = Notification.from_request(_request())
        assert n.notification_id == Notification.from_request(_request()).notification_id
        assert (
            n.notification_id
            != Notification.from_request(_request(recipient="u-2")).notification_id
        )


class TestRecipientIdsAreStrict:
    """A dict in ``superseded_author`` must not be ``str()``-ed into a partition
    key (``USER#{'not': 'a string'}``). Ids are StrictStr with no ``#``/whitespace; anything else is refused at the
    contract boundary, never coerced."""

    def _kwargs(self, **over):
        base = {
            "tenant_id": "t-1",
            "recipient_user_id": "u-1",
            "source_event_id": "evt-1",
            "source_event_time": "2026-01-01T00:00:00Z",
            "notification_type": NotificationType.COMMENT_MENTION,
            "title": "t",
            "body": "b",
        }
        base.update(over)
        return base

    @pytest.mark.parametrize(
        "bad",
        [{"not": "a string"}, ["u-1"], 42, "", "   ", "u#1", "a b", "x" * 257],
    )
    def test_bad_recipient_is_refused(self, bad):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            NotificationRequest(**self._kwargs(recipient_user_id=bad))

    @pytest.mark.parametrize("bad", [{"t": 1}, "", "t#1", None])
    def test_bad_tenant_is_refused(self, bad):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            NotificationRequest(**self._kwargs(tenant_id=bad))

    def test_entity_views_bridge_refuses_a_non_string_author(self):
        from notifications import entity_views_bridge_handler as b

        detail = {"tenant_id": "t-1", "superseded_author": {"not": "a string"}, "performed_by": "x"}
        assert b._recipient("EntityViewPublished", detail) is None
