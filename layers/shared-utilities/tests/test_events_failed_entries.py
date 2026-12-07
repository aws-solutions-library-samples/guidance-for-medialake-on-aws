"""PutEvents partial failures must not be reported as success.

EventBridge returns HTTP 200 with ``FailedEntryCount > 0`` and a per-entry
``ErrorCode`` when it rejects an entry (bad bus, throttling, internal failure).
``publish_event`` / ``publish_realtime`` used to discard the response and hand
back a fresh event id, so a dropped event was indistinguishable from a
delivered one. They now return ``None``, log at ERROR with the error code, and
count the failure on the ``MediaLake/Events PublishFailed`` EMF metric — while
still never raising into the request path.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.events import (
    EVENT_PUBLISH_FAILED_METRIC,
    EVENT_PUBLISH_FAILED_NAMESPACE,
    publish_event,
    publish_events,
    publish_realtime,
)
from shared_utilities.request_context import clear_request_context


@dataclass
class SampleEvent:
    source: str = "media-lake.test"
    detail_type: str = "TestEvent"
    item_id: str = ""


@pytest.fixture(autouse=True)
def _clean():
    import shared_utilities.events as events_mod

    clear_request_context()
    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original
    clear_request_context()


def _accepted() -> dict:
    return {"FailedEntryCount": 0, "Entries": [{"EventId": "eb-1"}]}


def _rejected(code: str = "InternalFailure") -> dict:
    return {
        "FailedEntryCount": 1,
        "Entries": [{"ErrorCode": code, "ErrorMessage": f"{code} happened"}],
    }


def _realtime(**overrides):
    kwargs = {
        "source": "media-lake.connectors",
        "tenant_id": "t-1",
        "channels": ["connectors:tenant:t-1"],
        "message_type": "connector.queue_stats",
        "payload": {"n": 1},
        "event_bus_name": "test-bus",
    }
    kwargs.update(overrides)
    return publish_realtime(**kwargs)


class TestRejectedEntryIsAFailure:
    @patch("shared_utilities.events._get_client")
    def test_publish_event_returns_none_on_failed_entry(self, mock_get_client, caplog):
        client = MagicMock()
        client.put_events.return_value = _rejected("ThrottlingException")
        mock_get_client.return_value = client

        with caplog.at_level(logging.ERROR, logger="shared_utilities.events"):
            result = publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")

        assert result is None
        record = next(r for r in caplog.records if "rejected" in r.getMessage())
        assert record.error_code == "ThrottlingException"
        assert record.source == "media-lake.test"
        assert record.detail_type == "TestEvent"
        # The payload itself is never logged.
        assert "i-1" not in record.getMessage()

    @patch("shared_utilities.events._get_client")
    def test_publish_realtime_returns_none_on_failed_entry(self, mock_get_client):
        client = MagicMock()
        client.put_events.return_value = _rejected()
        mock_get_client.return_value = client

        assert _realtime() is None

    @patch("shared_utilities.events._get_client")
    def test_publish_events_reports_per_entry_outcomes(self, mock_get_client):
        # One batched call; the second entry is rejected inside an HTTP 200.
        client = MagicMock()
        client.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"EventId": "a"}, {"ErrorCode": "InternalFailure"}, {"EventId": "c"}],
        }
        mock_get_client.return_value = client

        results = publish_events(
            [SampleEvent(item_id=str(i)) for i in range(3)], event_bus_name="test-bus"
        )

        assert [r is not None for r in results] == [True, False, True]

    @patch("shared_utilities.events._get_client")
    def test_failed_entry_emits_publish_failed_metric(self, mock_get_client, capsys):
        client = MagicMock()
        client.put_events.return_value = _rejected()
        mock_get_client.return_value = client

        publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")

        lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("{")]
        doc = json.loads(lines[-1])
        assert doc["_aws"]["CloudWatchMetrics"][0]["Namespace"] == EVENT_PUBLISH_FAILED_NAMESPACE
        assert doc[EVENT_PUBLISH_FAILED_METRIC] == 1
        assert doc["Source"] == "media-lake.test"
        assert doc["DetailType"] == "TestEvent"
        # The platform alarm watches the undimensioned series; the dimensioned
        # one is for attribution. Both must be declared or the alarm never sees
        # a datapoint (the per-queue escalation alarm failed exactly this way in
        # the dev drill).
        assert doc["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [[], ["Source", "DetailType"]]

    @patch("shared_utilities.events._get_client")
    def test_transport_error_also_counts_and_logs_at_error(self, mock_get_client, caplog, capsys):
        client = MagicMock()
        client.put_events.side_effect = RuntimeError("socket closed")
        mock_get_client.return_value = client

        with caplog.at_level(logging.ERROR, logger="shared_utilities.events"):
            assert publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus") is None

        assert any(r.levelno == logging.ERROR for r in caplog.records)
        assert EVENT_PUBLISH_FAILED_METRIC in capsys.readouterr().out


class TestAcceptedEntryStillSucceeds:
    @patch("shared_utilities.events._get_client")
    def test_zero_failed_entries_returns_id_and_emits_no_metric(self, mock_get_client, capsys):
        client = MagicMock()
        client.put_events.return_value = _accepted()
        mock_get_client.return_value = client

        assert publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus") is not None
        assert _realtime() is not None
        assert EVENT_PUBLISH_FAILED_METRIC not in capsys.readouterr().out

    @patch("shared_utilities.events._get_client")
    def test_non_dict_response_is_treated_as_accepted(self, mock_get_client):
        """A bare stub client (the shape every domain suite uses) must not read as a
        rejection — ``MagicMock.__int__`` is 1."""
        mock_get_client.return_value = MagicMock()

        assert publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus") is not None
