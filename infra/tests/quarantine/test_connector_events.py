"""Unit tests for Connector Service EventBridge integration (Gap 1).

Tests that EventSources includes CONNECTORS and that EventPublisher
works with the connector source.

"""

import os
import sys
from pathlib import Path

os.environ["POWERTOOLS_TRACE_DISABLED"] = "true"
os.environ["POWERTOOLS_DEV"] = "true"
os.environ["POWERTOOLS_LOG_LEVEL"] = "DEBUG"
os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "test"
os.environ["POWERTOOLS_SERVICE_NAME"] = "test-connector"

import pytest  # noqa: F401

# Add shared source to path
shared_src = Path(__file__).parent.parent.parent / "backend" / "src" / "shared"
sys.path.insert(0, str(shared_src))

from events import EventPublisher, EventSources  # noqa: E402


class TestEventSources:
    """Tests that connector event sources are defined."""

    def test_connectors_source_defined(self):
        assert hasattr(EventSources, "CONNECTORS")
        assert EventSources.CONNECTORS == "media-lake.connectors"

    def test_configuration_source_defined(self):
        assert hasattr(EventSources, "CONFIGURATION")
        assert EventSources.CONFIGURATION == "media-lake.config"

    def test_existing_sources_unchanged(self):
        assert EventSources.GROUPS == "media-lake.groups"
        assert EventSources.USERS == "media-lake.users"


class TestEventPublisherWithConnectors:
    """Tests EventPublisher works with connector events."""

    def test_publish_connector_event(self):
        from unittest.mock import MagicMock

        mock_client = MagicMock()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        event_id = publisher.publish(
            source=EventSources.CONNECTORS,
            detail_type="ConnectorCreated",
            tenant_id="tenant-1",
            correlation_id="req-123",
            performed_by="user-456",
            detail={"connectorId": "conn-1", "name": "Test"},
        )

        assert event_id  # Returns a UUID string
        mock_client.put_events.assert_called_once()
        call_args = mock_client.put_events.call_args
        entry = call_args.kwargs["Entries"][0]
        assert entry["Source"] == "media-lake.connectors"
        assert entry["DetailType"] == "ConnectorCreated"
        assert entry["EventBusName"] == "test-bus"

    def test_publish_batch_connector_events(self):
        from unittest.mock import MagicMock

        mock_client = MagicMock()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        events = [
            {
                "source": EventSources.CONNECTORS,
                "detail_type": "ConnectorCreated",
                "tenant_id": "t1",
                "correlation_id": "r1",
                "performed_by": "u1",
                "detail": {"connectorId": "c1"},
            },
            {
                "source": EventSources.CONNECTORS,
                "detail_type": "ConnectorDeleted",
                "tenant_id": "t1",
                "correlation_id": "r2",
                "performed_by": "u1",
                "detail": {"connectorId": "c2"},
            },
        ]

        ids = publisher.publish_batch(events)
        assert len(ids) == 2
        mock_client.put_events.assert_called_once()
        call_args = mock_client.put_events.call_args
        entries = call_args.kwargs["Entries"]
        assert len(entries) == 2
        assert entries[0]["DetailType"] == "ConnectorCreated"
        assert entries[1]["DetailType"] == "ConnectorDeleted"
