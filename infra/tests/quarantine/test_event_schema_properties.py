"""Property-based tests for event schema completeness.

**Event Schema Completeness**

For any event published to EventBridge, the event detail SHALL contain
eventId, tenantId, correlationId, timestamp, and performedBy fields
with non-empty values.
"""

import json
import re

from hypothesis import given, settings
from hypothesis import strategies as st
from shared.events import (
    EventEnvelope,
    EventPublisher,
    EventSources,
    EventTypes,
    create_event_detail,
    validate_event_detail,
)

# UUID regex pattern
UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)

# ISO 8601 timestamp pattern
ISO_TIMESTAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def is_valid_uuid(value: str) -> bool:
    """Check if a string is a valid UUID format."""
    return bool(UUID_PATTERN.match(value))


def is_valid_iso_timestamp(value: str) -> bool:
    """Check if a string is a valid ISO 8601 timestamp."""
    return bool(ISO_TIMESTAMP_PATTERN.match(value))


# Strategies for generating test data
uuid_strategy = st.uuids().map(str)
tenant_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_"
)
user_id_strategy = st.text(
    min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_"
)
source_strategy = st.sampled_from(
    [
        EventSources.GROUPS,
        EventSources.USERS,
        EventSources.PERMISSIONS,
        EventSources.AUTH,
    ]
)
detail_type_strategy = st.sampled_from(
    [
        EventTypes.GROUP_CREATED,
        EventTypes.GROUP_UPDATED,
        EventTypes.GROUP_DELETED,
        EventTypes.MEMBER_ADDED,
        EventTypes.MEMBER_REMOVED,
        EventTypes.PERMISSION_SETS_CHANGED,
    ]
)


class MockEventsClient:
    """Mock EventBridge client for testing."""

    def __init__(self) -> None:
        self.published_events: list[dict] = []

    def put_events(self, Entries: list[dict]) -> dict:
        self.published_events.extend(Entries)
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "mock-id"}]}


class TestEventSchemaCompleteness:
    """Property tests for event schema completeness."""

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
        source=source_strategy,
        detail_type=detail_type_strategy,
    )
    def test_published_event_contains_required_fields(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
        source: str,
        detail_type: str,
    ) -> None:
        """Property: Published events contain all required envelope fields.

        **Event Schema Completeness**
        """
        mock_client = MockEventsClient()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        publisher.publish(
            source=source,
            detail_type=detail_type,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
            detail={"groupId": "test-group"},
        )

        assert len(mock_client.published_events) == 1
        event = mock_client.published_events[0]
        detail = json.loads(event["Detail"])

        # Verify all required fields are present
        assert "eventId" in detail
        assert "tenantId" in detail
        assert "correlationId" in detail
        assert "timestamp" in detail
        assert "performedBy" in detail

        # Verify fields have non-empty values
        assert detail["eventId"]
        assert detail["tenantId"] == tenant_id
        assert detail["correlationId"] == correlation_id
        assert detail["performedBy"] == performed_by
        assert detail["timestamp"]

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_event_id_is_valid_uuid(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: Event ID is a valid UUID.

        **Event Schema Completeness**
        """
        mock_client = MockEventsClient()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        publisher.publish(
            source=EventSources.GROUPS,
            detail_type=EventTypes.GROUP_CREATED,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
            detail={},
        )

        detail = json.loads(mock_client.published_events[0]["Detail"])
        assert is_valid_uuid(detail["eventId"])

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_timestamp_is_valid_iso8601(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: Timestamp is a valid ISO 8601 format.

        **Event Schema Completeness**
        """
        mock_client = MockEventsClient()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        publisher.publish(
            source=EventSources.GROUPS,
            detail_type=EventTypes.GROUP_CREATED,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
            detail={},
        )

        detail = json.loads(mock_client.published_events[0]["Detail"])
        assert is_valid_iso_timestamp(detail["timestamp"])

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
        source=source_strategy,
        detail_type=detail_type_strategy,
    )
    def test_event_includes_source_and_detail_type(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
        source: str,
        detail_type: str,
    ) -> None:
        """Property: Event includes correct source and detail type."""
        mock_client = MockEventsClient()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        publisher.publish(
            source=source,
            detail_type=detail_type,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
            detail={},
        )

        event = mock_client.published_events[0]
        assert event["Source"] == source
        assert event["DetailType"] == detail_type


class TestEventEnvelope:
    """Property tests for event envelope."""

    @settings(max_examples=100)
    @given(
        event_id=uuid_strategy,
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_envelope_to_dict_contains_all_fields(
        self,
        event_id: str,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: Envelope to_dict contains all required fields."""
        envelope = EventEnvelope(
            event_id=event_id,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            timestamp="2024-01-01T00:00:00Z",
            performed_by=performed_by,
        )

        result = envelope.to_dict()

        assert result["eventId"] == event_id
        assert result["tenantId"] == tenant_id
        assert result["correlationId"] == correlation_id
        assert result["timestamp"] == "2024-01-01T00:00:00Z"
        assert result["performedBy"] == performed_by
        assert result["version"] == "2.0"


class TestCreateEventDetail:
    """Property tests for create_event_detail helper."""

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_create_event_detail_includes_required_fields(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: create_event_detail includes all required fields."""
        detail = create_event_detail(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
            customField="value",
        )

        assert detail["tenantId"] == tenant_id
        assert detail["correlationId"] == correlation_id
        assert detail["performedBy"] == performed_by
        assert is_valid_uuid(detail["eventId"])
        assert is_valid_iso_timestamp(detail["timestamp"])
        assert detail["version"] == "2.0"
        assert detail["customField"] == "value"


class TestValidateEventDetail:
    """Property tests for event detail validation."""

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_valid_detail_passes_validation(
        self,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: Valid event detail passes validation."""
        detail = create_event_detail(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            performed_by=performed_by,
        )

        missing = validate_event_detail(detail)

        assert len(missing) == 0

    @settings(max_examples=50)
    @given(
        missing_field=st.sampled_from(
            [
                "eventId",
                "tenantId",
                "correlationId",
                "timestamp",
                "performedBy",
            ]
        )
    )
    def test_missing_field_fails_validation(self, missing_field: str) -> None:
        """Property: Missing required field fails validation."""
        detail = {
            "eventId": "test-id",
            "tenantId": "tenant-123",
            "correlationId": "corr-456",
            "timestamp": "2024-01-01T00:00:00Z",
            "performedBy": "user-789",
        }

        # Remove the field
        del detail[missing_field]

        missing = validate_event_detail(detail)

        assert missing_field in missing


class TestBatchPublishing:
    """Property tests for batch event publishing."""

    @settings(max_examples=50)
    @given(
        num_events=st.integers(min_value=1, max_value=5),
        tenant_id=tenant_id_strategy,
        correlation_id=uuid_strategy,
        performed_by=user_id_strategy,
    )
    def test_batch_publish_all_events(
        self,
        num_events: int,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
    ) -> None:
        """Property: Batch publish sends all events."""
        mock_client = MockEventsClient()
        publisher = EventPublisher(event_bus_name="test-bus", events_client=mock_client)

        events = [
            {
                "source": EventSources.GROUPS,
                "detail_type": EventTypes.GROUP_CREATED,
                "tenant_id": tenant_id,
                "correlation_id": correlation_id,
                "performed_by": performed_by,
                "detail": {"index": i},
            }
            for i in range(num_events)
        ]

        event_ids = publisher.publish_batch(events)

        assert len(event_ids) == num_events
        assert len(mock_client.published_events) == num_events

        # Verify each event has required fields
        for event in mock_client.published_events:
            detail = json.loads(event["Detail"])
            assert "eventId" in detail
            assert "tenantId" in detail
            assert "correlationId" in detail
            assert "timestamp" in detail
            assert "performedBy" in detail
