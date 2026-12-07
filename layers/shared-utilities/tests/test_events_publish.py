"""Tests for shared_utilities.events.publish_event — P2 API/Response module.

Covers: publish_event envelope fields, missing bus name, exception suppression,
lazy client initialization, context metadata injection.
"""

import json
import os
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.events import (
    publish_event,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Test domain event dataclass
# ---------------------------------------------------------------------------


@dataclass
class SampleEvent:
    source: str = "media-lake.test"
    detail_type: str = "TestEvent"
    item_id: str = ""
    tenant_id: str = ""


@dataclass
class FailingEvent:
    source: str = "media-lake.test"
    detail_type: str = "FailEvent"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_context():
    """Ensure request context is clean before/after each test."""
    clear_request_context()
    yield
    clear_request_context()


@pytest.fixture(autouse=True)
def _reset_client():
    """Reset the module-level events client between tests."""
    import shared_utilities.events as events_mod

    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original


# ---------------------------------------------------------------------------
# publish_event — envelope fields
# ---------------------------------------------------------------------------


class TestPublishEventEnvelope:
    @patch("shared_utilities.events._get_client")
    def test_returns_event_id(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        result = publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")
        assert result is not None
        # UUID format
        assert len(result) == 36

    @patch("shared_utilities.events._get_client")
    def test_detail_contains_envelope_fields(self, mock_get_client):
        """Envelope fields (event_id, timestamp, correlation_id, performed_by) are injected."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(
            RequestContext(
                tenant_id="t-123",
                correlation_id="corr-abc",
                user_id="u-456",
            )
        )

        # Use FailingEvent which has no tenant_id field so context tenant_id is injected
        publish_event(FailingEvent(), event_bus_name="test-bus")

        call_args = mock_client.put_events.call_args
        entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
        entry = entries[0]
        detail = json.loads(entry["Detail"])

        assert "event_id" in detail
        assert "timestamp" in detail
        assert detail["tenant_id"] == "t-123"
        assert detail["correlation_id"] == "corr-abc"
        assert detail["performed_by"] == "u-456"

    @patch("shared_utilities.events._get_client")
    def test_source_and_detail_type_in_entry(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")

        call_args = mock_client.put_events.call_args
        entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
        entry = entries[0]

        assert entry["Source"] == "media-lake.test"
        assert entry["DetailType"] == "TestEvent"
        assert entry["EventBusName"] == "test-bus"

    @patch("shared_utilities.events._get_client")
    def test_source_and_detail_type_not_in_detail(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")

        call_args = mock_client.put_events.call_args
        entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
        detail = json.loads(entries[0]["Detail"])

        assert "source" not in detail
        assert "detail_type" not in detail

    @patch("shared_utilities.events._get_client")
    def test_custom_fields_in_detail(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        publish_event(SampleEvent(item_id="i-99"), event_bus_name="test-bus")

        call_args = mock_client.put_events.call_args
        entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
        detail = json.loads(entries[0]["Detail"])

        assert detail["item_id"] == "i-99"


# ---------------------------------------------------------------------------
# publish_event — missing bus name
# ---------------------------------------------------------------------------


class TestPublishEventMissingBus:
    def test_returns_none_when_no_bus_name(self):
        result = publish_event(SampleEvent(item_id="i-1"))
        assert result is None

    def test_returns_none_when_env_var_empty(self):
        with patch.dict(os.environ, {"EVENT_BUS_NAME": ""}, clear=False):
            result = publish_event(SampleEvent(item_id="i-1"))
            assert result is None

    @patch("shared_utilities.events._get_client")
    def test_uses_env_var_when_no_override(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        with patch.dict(os.environ, {"EVENT_BUS_NAME": "env-bus"}, clear=False):
            result = publish_event(SampleEvent(item_id="i-1"))
            assert result is not None

            call_args = mock_client.put_events.call_args
            entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
            assert entries[0]["EventBusName"] == "env-bus"


# ---------------------------------------------------------------------------
# publish_event — exception suppression
# ---------------------------------------------------------------------------


class TestPublishEventExceptionSuppression:
    @patch("shared_utilities.events._get_client")
    def test_suppresses_put_events_exception(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.put_events.side_effect = Exception("Network error")
        mock_get_client.return_value = mock_client

        result = publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")
        assert result is None

    @patch("shared_utilities.events._get_client")
    def test_does_not_raise_on_boto3_error(self, mock_get_client):
        from botocore.exceptions import ClientError

        mock_client = MagicMock()
        mock_client.put_events.side_effect = ClientError(
            {"Error": {"Code": "InternalFailure", "Message": "fail"}},
            "PutEvents",
        )
        mock_get_client.return_value = mock_client

        # Should not raise
        result = publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")
        assert result is None


# ---------------------------------------------------------------------------
# publish_event — attribution
# ---------------------------------------------------------------------------


def _detail_of(mock_client):
    """Extract the parsed Detail dict from a put_events mock call."""
    call_args = mock_client.put_events.call_args
    entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
    return json.loads(entries[0]["Detail"])


class TestPublishEventAttribution:
    """performed_by attribution for user vs. service principals."""

    @patch("shared_utilities.events._get_client")
    def test_user_performed_by_is_user_id(self, mock_get_client):
        """A user context → performed_by == user_id (unchanged behaviour)."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(tenant_id="t-1", user_id="u-456"))
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert _detail_of(mock_client)["performed_by"] == "u-456"

    @patch("shared_utilities.events._get_client")
    def test_service_performed_by_is_prefixed(self, mock_get_client):
        """A service context → performed_by == 'service:{principal_id}'."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(
            RequestContext(
                tenant_id="t-1",
                principal_type="service",
                principal_id="groups-service",
            )
        )
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert _detail_of(mock_client)["performed_by"] == "service:groups-service"

    @patch("shared_utilities.events._get_client")
    def test_no_principal_has_no_performed_by(self, mock_get_client):
        """No recognised principal → no performed_by key (unchanged)."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(tenant_id="t-1"))
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert "performed_by" not in _detail_of(mock_client)

    @patch("shared_utilities.events._get_client")
    def test_service_distinguishable_from_user(self, mock_get_client):
        """The service prefix makes machine actions distinguishable from a user id."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(principal_type="service", principal_id="teams-service"))
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert _detail_of(mock_client)["performed_by"].startswith("service:")

    @patch("shared_utilities.events._get_client")
    def test_service_falls_back_to_user_id_when_no_principal_id(self, mock_get_client):
        """A service context missing principal_id but carrying user_id still gets a
        non-blank service:{id} attribution (never a blank actor for a recognised
        principal — AC #2)."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(
            RequestContext(principal_type="service", principal_id="", user_id="u-legacy")
        )
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert _detail_of(mock_client)["performed_by"] == "service:u-legacy"

    @patch("shared_utilities.events._get_client")
    def test_api_key_performed_by_is_prefixed(self, mock_get_client):
        """An api_key context → performed_by == 'api_key:{principal_id}'."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(
            RequestContext(
                tenant_id="t-1",
                principal_type="api_key",
                principal_id="key-123",
            )
        )
        publish_event(FailingEvent(), event_bus_name="test-bus")

        assert _detail_of(mock_client)["performed_by"] == "api_key:key-123"

    @patch("shared_utilities.events._get_client")
    def test_api_key_distinguishable_from_user_and_service(self, mock_get_client):
        """The api_key prefix keeps programmatic actions distinct from users/services."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(principal_type="api_key", principal_id="key-abc"))
        publish_event(FailingEvent(), event_bus_name="test-bus")

        performed_by = _detail_of(mock_client)["performed_by"]
        assert performed_by.startswith("api_key:")
        assert not performed_by.startswith("service:")


class TestPublishEventsBatchAttribution:
    """Service attribution flows through the plural publish_events() path too.

    ``publish_events`` delegates to ``publish_event`` per event; existing plural
    tests mock ``publish_event`` out, so they never exercise attribution through
    the batch entrypoint. This drives the REAL ``publish_event`` so the service
    ``performed_by`` is verified end-to-end for a batch (AC #2).
    """

    @patch("shared_utilities.events._get_client")
    def test_batch_service_events_are_attributed(self, mock_get_client):
        from shared_utilities.events import publish_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(principal_type="service", principal_id="groups-service"))
        results = publish_events([FailingEvent(), FailingEvent()], event_bus_name="test-bus")

        assert len(results) == 2
        assert all(r is not None for r in results)
        # Every put_events call in the batch carries the service attribution.
        for call in mock_client.put_events.call_args_list:
            entries = call.kwargs["Entries"] if "Entries" in call.kwargs else call.args[0]
            detail = json.loads(entries[0]["Detail"])
            assert detail["performed_by"] == "service:groups-service"

    @patch("shared_utilities.events._get_client")
    def test_batch_user_events_keep_user_id(self, mock_get_client):
        from shared_utilities.events import publish_events

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(tenant_id="t-1", user_id="u-9"))
        publish_events([FailingEvent()], event_bus_name="test-bus")

        entry = mock_client.put_events.call_args.kwargs["Entries"][0]
        assert json.loads(entry["Detail"])["performed_by"] == "u-9"


# ---------------------------------------------------------------------------
# publish_event — context metadata
# ---------------------------------------------------------------------------


class TestPublishEventContextMetadata:
    @patch("shared_utilities.events._get_client")
    def test_no_context_still_publishes(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        result = publish_event(SampleEvent(item_id="i-1"), event_bus_name="test-bus")
        assert result is not None

    @patch("shared_utilities.events._get_client")
    def test_tenant_id_from_event_not_overwritten(self, mock_get_client):
        """If the event dataclass has tenant_id, it should appear in detail."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        set_request_context(RequestContext(tenant_id="ctx-tenant"))
        publish_event(
            SampleEvent(item_id="i-1", tenant_id="event-tenant"),
            event_bus_name="test-bus",
        )

        call_args = mock_client.put_events.call_args
        entries = call_args[1]["Entries"] if "Entries" in call_args[1] else call_args[0][0]
        detail = json.loads(entries[0]["Detail"])

        # tenant_id from the dataclass field is preserved
        assert detail["tenant_id"] == "event-tenant"
