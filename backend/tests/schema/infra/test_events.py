"""Tests for the Schema Service event gateway (record, then publish the committed entries).

``record`` envelopes a schema event for the outbox without sending anything; the source is
``media-lake.schema`` and the detail-type the registry's PascalCase name. ``publish_recorded``
sends committed entries and reports how many the bus did not take, without raising.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.events import (
    EVENT_SOURCE,
    BlockArchived,
    BlockVersionPublished,
    PathRemovalRequested,
)
from infra.events import publish_recorded, record
from moto import mock_aws


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("EVENT_BUS_NAME", "test-schema-bus")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("OUTBOX_TABLE_NAME", raising=False)


@pytest.fixture
def _reset_events_client():
    import shared_utilities.events as events_mod

    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original


class TestRecord:
    def test_record_envelopes_without_sending(self) -> None:
        event = BlockArchived(block_id="blk-001", tenant_id="t-1", namespace="technical.audio")
        with patch("shared_utilities.events._send") as send:
            entry = record(event)
        send.assert_not_called()
        detail = json.loads(entry.event.detail_json)
        assert entry.event.source == EVENT_SOURCE
        assert entry.event.detail_type == "BlockArchived"
        assert detail["block_id"] == "blk-001"
        assert detail["event_id"] == entry.event.event_id
        assert entry.sk.endswith(entry.event.event_id)

    def test_the_event_tenant_is_kept_over_the_request_tenant(self) -> None:
        """The write tenant (SYSTEM for a platform admin) must survive the envelope."""
        with patch("shared_utilities.events.get_request_context") as ctx:
            ctx.return_value = MagicMock(tenant_id="t-admin", correlation_id="c", user_id="u")
            entry = record(BlockArchived(block_id="blk-1", tenant_id="SYSTEM"))
        assert json.loads(entry.event.detail_json)["tenant_id"] == "SYSTEM"


class TestPublishRecorded:
    @pytest.mark.parametrize(
        "event",
        [
            BlockVersionPublished(
                block_id="blk-abc", tenant_id="t-456", namespace="technical.audio", major=2
            ),
            PathRemovalRequested(
                tenant_id="t-456",
                profile_id="prf-1",
                mount_id="mnt-1",
                block_id="blk-abc",
                major=1,
                profile_revision=3,
                removed_paths=[{"path": "technical.audio", "disposition": "removed"}],
            ),
        ],
        ids=["block-version-published", "path-removal-requested"],
    )
    @mock_aws
    def test_the_event_reaches_the_bus(self, event, _reset_events_client) -> None:
        boto3.client("events", region_name="us-east-1").create_event_bus(Name="test-schema-bus")
        with patch("shared_utilities.events.get_request_context") as ctx:
            ctx.return_value = MagicMock(
                tenant_id="t-456", correlation_id="corr-1", user_id="user-789"
            )
            entry = record(event)
        assert publish_recorded([entry]) == 0

    def test_a_refusal_is_counted_never_raised(self) -> None:
        entry = record(BlockArchived(block_id="blk-001", tenant_id="t-1"))
        with patch("shared_utilities.outbox.publish_prepared", return_value=[False]):
            assert publish_recorded([entry]) == 1

    def test_no_bus_leaves_everything_for_the_relay(self, monkeypatch) -> None:
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        entry = record(BlockArchived(block_id="blk-001", tenant_id="t-1"))
        assert publish_recorded([entry]) == 1
