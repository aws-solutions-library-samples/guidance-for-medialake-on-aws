"""Tests for events module — publish_events batch and validate_event_detail.

Correctness Properties 2, 3.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

from shared_utilities.events import REQUIRED_EVENT_FIELDS, publish_events, validate_event_detail

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class FakeEvent:
    source: str = "media-lake.test"
    detail_type: str = "TestEvent"
    tenant_id: str = "t-1"


# ---------------------------------------------------------------------------
# validate_event_detail
# ---------------------------------------------------------------------------


class TestValidateEventDetail:
    """Test event detail validation."""

    def test_all_fields_present_returns_empty(self):
        """all required fields present → empty list."""
        detail = {
            "event_id": "e-1",
            "tenant_id": "t-1",
            "correlation_id": "c-1",
            "timestamp": "2024-01-01T00:00:00Z",
            "performed_by": "user-1",
        }
        assert validate_event_detail(detail) == []

    def test_missing_all_fields_returns_all(self):
        """all missing → returns all field names."""
        assert set(validate_event_detail({})) == set(REQUIRED_EVENT_FIELDS)

    def test_missing_some_fields(self):
        detail = {"event_id": "e-1", "tenant_id": "t-1"}
        missing = validate_event_detail(detail)
        assert set(missing) == {"correlation_id", "timestamp", "performed_by"}

    def test_falsy_values_treated_as_missing(self):
        """Empty strings and None are treated as missing."""
        detail = {
            "event_id": "",
            "tenant_id": None,
            "correlation_id": "c-1",
            "timestamp": "ts",
            "performed_by": "u-1",
        }
        missing = validate_event_detail(detail)
        assert set(missing) == {"event_id", "tenant_id"}

    def test_extra_fields_ignored(self):
        detail = {
            "event_id": "e-1",
            "tenant_id": "t-1",
            "correlation_id": "c-1",
            "timestamp": "ts",
            "performed_by": "u-1",
            "extraField": "ignored",
        }
        assert validate_event_detail(detail) == []


# ---------------------------------------------------------------------------
# publish_events
# ---------------------------------------------------------------------------


class TestPublishEvents:
    """Batch publishing: one call per chunk, one verdict per event, order kept.

    ``publish_events`` used to call ``publish_event`` once per event (finding E-5 of
    the EventsV2 design). It now builds every envelope first and sends them in as few
    ``PutEvents`` calls as the bus allows — 10 per call on classic, 100 on EventsV2 —
    while each entry is still accepted or rejected on its own.

    """

    @staticmethod
    def _client(*responses):
        client = MagicMock()
        client.put_events.side_effect = list(responses)
        return client

    @staticmethod
    def _ok(n):
        return {"FailedEntryCount": 0, "Entries": [{"EventId": f"eb-{i}"} for i in range(n)]}

    @patch("shared_utilities.events._get_client")
    def test_returns_list_of_same_length(self, mock_get_client):
        """returns list matching input length."""
        mock_get_client.return_value = self._client(self._ok(3))
        result = publish_events([FakeEvent(), FakeEvent(), FakeEvent()], event_bus_name="b")
        assert len(result) == 3 and all(result)
        assert len(set(result)) == 3

    @patch("shared_utilities.events._get_client")
    def test_empty_list_returns_empty(self, mock_get_client):
        assert publish_events([]) == []
        mock_get_client.assert_not_called()

    @patch("shared_utilities.events._get_client")
    def test_failed_event_returns_none(self, mock_get_client):
        """failed entries get None, others continue."""
        mock_get_client.return_value = self._client(
            {
                "FailedEntryCount": 1,
                "Entries": [{"EventId": "a"}, {"ErrorCode": "X"}, {"EventId": "c"}],
            }
        )
        result = publish_events([FakeEvent(), FakeEvent(), FakeEvent()], event_bus_name="b")
        assert result[0] and result[1] is None and result[2]

    @patch("shared_utilities.events._get_client")
    def test_one_call_per_ten_on_classic(self, mock_get_client):
        """batched, bus name carried on every entry."""
        client = self._client(self._ok(10), self._ok(2))
        mock_get_client.return_value = client
        publish_events([FakeEvent() for _ in range(12)], event_bus_name="my-bus")
        assert client.put_events.call_count == 2
        first = client.put_events.call_args_list[0].kwargs["Entries"]
        assert len(first) == 10
        assert {e["EventBusName"] for e in first} == {"my-bus"}

    @patch("shared_utilities.events._get_client")
    def test_order_preserved(self, mock_get_client):
        """order matches input."""
        client = self._client(self._ok(2))
        mock_get_client.return_value = client
        publish_events([FakeEvent(tenant_id="t-1"), FakeEvent(tenant_id="t-2")], event_bus_name="b")
        sent = client.put_events.call_args.kwargs["Entries"]
        assert [json.loads(e["Detail"])["tenant_id"] for e in sent] == ["t-1", "t-2"]
