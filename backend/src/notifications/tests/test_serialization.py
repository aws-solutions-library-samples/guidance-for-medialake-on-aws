"""
Serialization Property Tests

Property-based tests for notification model round-trips via
``model_dump`` / ``model_validate``. After the snake_case refactor
every model inherits from ``InternalModel``, so attribute names match
DynamoDB keys and internal JSON handoff keys one-to-one.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from ..models import (
    Notification,
    NotificationPreferences,
    NotificationPriority,
    NotificationRequest,
    NotificationType,
)

# Strategies for generating test data
notification_type_strategy = st.sampled_from(list(NotificationType))
priority_strategy = st.sampled_from(list(NotificationPriority))
optional_string_strategy = st.one_of(st.none(), st.text(min_size=1, max_size=100))
optional_dict_strategy = st.one_of(
    st.none(),
    st.dictionaries(
        keys=st.text(min_size=1, max_size=20),
        values=st.one_of(st.text(), st.integers(), st.booleans()),
        max_size=5,
    ),
)


class TestNotificationSerialization:
    """Tests for Notification serialization round-trip.

    **Notification Round-Trip Serialization**
    """

    @settings(max_examples=100)
    @given(
        notification_type=notification_type_strategy,
        priority=priority_strategy,
        title=st.text(min_size=1, max_size=100),
        body=st.text(min_size=0, max_size=500),
        read=st.booleans(),
        action_url=optional_string_strategy,
        group_key=optional_string_strategy,
    )
    def test_notification_round_trip(
        self,
        notification_type: NotificationType,
        priority: NotificationPriority,
        title: str,
        body: str,
        read: bool,
        action_url: str | None,
        group_key: str | None,
    ):
        """For any valid Notification, dumping to a dict and validating
        back SHALL produce an equivalent Notification.
        """
        original = Notification(
            notification_id="test-id",
            tenant_id="test-tenant",
            user_id="test-user",
            type=notification_type,
            title=title,
            body=body,
            priority=priority,
            read=read,
            timestamp="2024-01-01T00:00:00",
            action_url=action_url,
            group_key=group_key,
        )

        serialized = original.model_dump(mode="json")
        deserialized = Notification.model_validate(serialized)

        # Verify every field survives the round-trip.
        assert deserialized.notification_id == original.notification_id
        assert deserialized.tenant_id == original.tenant_id
        assert deserialized.user_id == original.user_id
        assert deserialized.type == original.type
        assert deserialized.title == original.title
        assert deserialized.body == original.body
        assert deserialized.priority == original.priority
        assert deserialized.read == original.read
        assert deserialized.action_url == original.action_url
        assert deserialized.group_key == original.group_key

    @settings(max_examples=100)
    @given(
        notification_type=notification_type_strategy,
        priority=priority_strategy,
        title=st.text(min_size=1, max_size=100),
        body=st.text(min_size=0, max_size=500),
        read=st.booleans(),
    )
    def test_notification_dump_uses_snake_case_only(
        self,
        notification_type: NotificationType,
        priority: NotificationPriority,
        title: str,
        body: str,
        read: bool,
    ):
        """``model_dump`` SHALL emit snake_case keys only (no alias
        translation). This is the invariant that lets repositories use
        the dump result as a DynamoDB item body directly.
        """
        notification = Notification(
            notification_id="n-1",
            tenant_id="t-1",
            user_id="u-1",
            type=notification_type,
            title=title,
            body=body,
            priority=priority,
            read=read,
            timestamp="2024-01-01T00:00:00",
        )

        dumped = notification.model_dump(mode="json")

        # Every key must be lowercase snake_case (no uppercase letters).
        for key in dumped:
            assert key == key.lower(), f"Unexpected camelCase key in dump: {key!r}"


class TestNotificationRequestSerialization:
    """Tests for NotificationRequest serialization round-trip."""

    @settings(max_examples=100)
    @given(
        notification_type=notification_type_strategy,
        priority=priority_strategy,
        title=st.text(min_size=1, max_size=100),
        body=st.text(min_size=0, max_size=500),
        action_url=optional_string_strategy,
        group_key=optional_string_strategy,
    )
    def test_notification_request_round_trip(
        self,
        notification_type: NotificationType,
        priority: NotificationPriority,
        title: str,
        body: str,
        action_url: str | None,
        group_key: str | None,
    ):
        """For any valid NotificationRequest, dumping and validating back
        SHALL produce an equivalent NotificationRequest.
        """
        original = NotificationRequest(
            tenant_id="test-tenant",
            recipient_user_id="test-user",
            source_event_id="evt-1",
            source_event_time="2024-01-01T00:00:00Z",
            notification_type=notification_type,
            title=title,
            body=body,
            priority=priority,
            action_url=action_url,
            group_key=group_key,
        )

        serialized = original.model_dump(mode="json")
        deserialized = NotificationRequest.model_validate(serialized)

        assert deserialized.tenant_id == original.tenant_id
        assert deserialized.recipient_user_id == original.recipient_user_id
        assert deserialized.notification_type == original.notification_type
        assert deserialized.title == original.title
        assert deserialized.body == original.body
        assert deserialized.priority == original.priority
        assert deserialized.action_url == original.action_url
        assert deserialized.group_key == original.group_key


class TestNotificationPreferencesSerialization:
    """Tests for NotificationPreferences serialization round-trip."""

    @settings(max_examples=100)
    @given(
        disabled_types=st.lists(notification_type_strategy, max_size=5, unique=True),
        realtime_enabled=st.booleans(),
        email_enabled=st.booleans(),
        push_enabled=st.booleans(),
    )
    def test_preferences_round_trip(
        self,
        disabled_types: list,
        realtime_enabled: bool,
        email_enabled: bool,
        push_enabled: bool,
    ):
        """For any valid NotificationPreferences, dumping and validating
        back SHALL produce an equivalent NotificationPreferences.
        """
        original = NotificationPreferences(
            tenant_id="test-tenant",
            user_id="test-user",
            disabled_types=disabled_types,
            realtime_enabled=realtime_enabled,
            email_enabled=email_enabled,
            push_enabled=push_enabled,
        )

        serialized = original.model_dump(mode="json")
        deserialized = NotificationPreferences.model_validate(serialized)

        assert deserialized.tenant_id == original.tenant_id
        assert deserialized.user_id == original.user_id
        assert set(deserialized.disabled_types) == set(original.disabled_types)
        assert deserialized.realtime_enabled == original.realtime_enabled
        assert deserialized.email_enabled == original.email_enabled
        assert deserialized.push_enabled == original.push_enabled


class TestNotificationFromRequest:
    """Tests for creating Notification from NotificationRequest."""

    @settings(max_examples=100)
    @given(
        notification_type=notification_type_strategy,
        priority=priority_strategy,
        title=st.text(min_size=1, max_size=100),
        body=st.text(min_size=0, max_size=500),
    )
    def test_notification_from_request_preserves_data(
        self,
        notification_type: NotificationType,
        priority: NotificationPriority,
        title: str,
        body: str,
    ):
        """Creating a Notification from a NotificationRequest SHALL preserve
        all relevant data from the request.
        """
        request = NotificationRequest(
            tenant_id="test-tenant",
            recipient_user_id="test-user",
            source_event_id="evt-1",
            source_event_time="2024-01-01T00:00:00Z",
            notification_type=notification_type,
            title=title,
            body=body,
            priority=priority,
        )

        notification = Notification.from_request(request)

        assert notification.tenant_id == request.tenant_id
        assert notification.user_id == request.recipient_user_id
        assert notification.type == request.notification_type
        assert notification.title == request.title
        assert notification.body == request.body
        assert notification.priority == request.priority
        assert notification.read is False  # New notifications are unread
        # Deterministic effect key (ML-009): same request -> same id, every time.
        assert notification.notification_id == Notification.from_request(request).notification_id
        # The visible time is the SOURCE event's time, never processing time.
        assert notification.timestamp == request.source_event_time
