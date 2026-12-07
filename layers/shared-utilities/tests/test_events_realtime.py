"""Tests for shared_utilities.events.publish_realtime — generalized realtime envelope.

Covers: envelope shape (channels/message_type/payload/coalesce_key), missing
bus/tenant/channels suppression, exception suppression, and context metadata.
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.events import publish_realtime
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)


@pytest.fixture(autouse=True)
def _clean_context():
    clear_request_context()
    yield
    clear_request_context()


@pytest.fixture(autouse=True)
def _reset_client():
    import shared_utilities.events as events_mod

    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original


@pytest.fixture()
def _bus_env():
    with patch.dict(os.environ, {"EVENT_BUS_NAME": "test-bus"}):
        yield


def _publish(client: MagicMock, **over):
    kwargs = {
        "source": "media-lake.connectors",
        "tenant_id": "t-1",
        "channels": ["connectors:tenant:t-1"],
        "message_type": "connector.queue_stats",
        "payload": {"connector_id": "c-1", "queue_depth": 3},
        "coalesce_key": "c-1",
    }
    kwargs.update(over)
    import shared_utilities.events as events_mod

    events_mod._events_client = client
    return publish_realtime(**kwargs)


class TestPublishRealtime:
    def test_envelope_shape(self, _bus_env) -> None:
        client = MagicMock()
        event_id = _publish(client)

        assert event_id is not None
        entry = client.put_events.call_args.kwargs["Entries"][0]
        assert entry["Source"] == "media-lake.connectors"
        assert entry["DetailType"] == "RealtimePublishRequested"
        assert entry["EventBusName"] == "test-bus"
        detail = json.loads(entry["Detail"])
        assert detail["tenant_id"] == "t-1"
        assert detail["channels"] == ["connectors:tenant:t-1"]
        assert detail["message_type"] == "connector.queue_stats"
        assert detail["payload"]["queue_depth"] == 3
        assert detail["coalesce_key"] == "c-1"
        assert detail["event_id"] == event_id
        assert detail["timestamp"].endswith("Z")

    def test_coalesce_key_omitted_when_none(self, _bus_env) -> None:
        client = MagicMock()
        _publish(client, coalesce_key=None)
        detail = json.loads(client.put_events.call_args.kwargs["Entries"][0]["Detail"])
        assert "coalesce_key" not in detail

    def test_missing_bus_suppresses(self) -> None:
        client = MagicMock()
        with patch.dict(os.environ, {"EVENT_BUS_NAME": ""}):
            assert _publish(client) is None
        client.put_events.assert_not_called()

    def test_missing_tenant_or_channels_suppresses(self, _bus_env) -> None:
        client = MagicMock()
        assert _publish(client, tenant_id="") is None
        assert _publish(client, channels=[]) is None
        client.put_events.assert_not_called()

    def test_put_events_failure_suppressed(self, _bus_env) -> None:
        client = MagicMock()
        client.put_events.side_effect = RuntimeError("boom")
        assert _publish(client) is None  # never raises

    def test_context_metadata_injected(self, _bus_env) -> None:
        set_request_context(
            RequestContext(
                tenant_id="t-1",
                user_id="u-9",
                correlation_id="corr-42",
            )
        )
        client = MagicMock()
        _publish(client)
        detail = json.loads(client.put_events.call_args.kwargs["Entries"][0]["Detail"])
        assert detail["correlation_id"] == "corr-42"
        assert detail["performed_by"] == "u-9"
