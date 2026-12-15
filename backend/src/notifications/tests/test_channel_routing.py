"""
Channel Routing Property Tests

Property-based tests for notification channel routing.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from ..models import (
    Notification,
    NotificationPreferences,
    NotificationPriority,
    NotificationType,
)
from ..utils.channel_router import (
    ROUTING_TABLE,
    get_delivery_channels,
    should_persist,
)

# Strategies for generating test data
notification_type_strategy = st.sampled_from(list(NotificationType))
priority_strategy = st.sampled_from(list(NotificationPriority))


def make_notification(
    notification_type: NotificationType,
    priority: NotificationPriority = NotificationPriority.NORMAL,
) -> Notification:
    """Create a test notification."""
    return Notification(
        notification_id="test-id",
        tenant_id="test-tenant",
        user_id="test-user",
        type=notification_type,
        title="Test",
        body="Test body",
        priority=priority,
        read=False,
        timestamp="2024-01-01T00:00:00",
    )


def make_preferences(
    user_id: str = "test-user",
    realtime_enabled: bool = True,
) -> NotificationPreferences:
    """Create test preferences."""
    return NotificationPreferences(
        tenant_id="test-tenant",
        user_id=user_id,
        realtime_enabled=realtime_enabled,
    )


class TestChannelRoutingByType:
    """Tests for channel routing by notification type.

    **Channel Routing by Type**
    """

    @settings(max_examples=100)
    @given(notification_type=notification_type_strategy)
    def test_normal_priority_follows_routing_table(self, notification_type: NotificationType):
        """For any notification type with normal priority, the channel routing
        SHALL return channels consistent with the routing table.
        """
        notification = make_notification(notification_type, NotificationPriority.NORMAL)
        preferences = make_preferences()

        channels = get_delivery_channels(notification, preferences)
        config = ROUTING_TABLE[notification_type]

        # Check toast routing
        if config.toast:
            assert "toast" in channels
        else:
            assert "toast" not in channels

        # Check notification center routing
        if config.notification_center:
            assert "notification_center" in channels
        else:
            assert "notification_center" not in channels


class TestHighPriorityOverride:
    """Tests for high priority override.

    **Priority Override - High**
    """

    @settings(max_examples=100)
    @given(notification_type=notification_type_strategy)
    def test_high_priority_always_includes_toast(self, notification_type: NotificationType):
        """For any notification with priority "high", the routing function
        SHALL include "toast" in the returned channels regardless of type defaults.
        """
        notification = make_notification(notification_type, NotificationPriority.HIGH)
        preferences = make_preferences()

        channels = get_delivery_channels(notification, preferences)

        assert "toast" in channels


class TestLowPriorityOverride:
    """Tests for low priority override.

    **Priority Override - Low**
    """

    @settings(max_examples=100)
    @given(notification_type=notification_type_strategy)
    def test_low_priority_never_includes_toast(self, notification_type: NotificationType):
        """For any notification with priority "low", the routing function
        SHALL NOT include "toast" in the returned channels regardless of type defaults.
        """
        notification = make_notification(notification_type, NotificationPriority.LOW)
        preferences = make_preferences()

        channels = get_delivery_channels(notification, preferences)

        assert "toast" not in channels


class TestPersistenceDetermination:
    """Tests for notification persistence determination.

    **Notification Persistence Determination**
    """

    @settings(max_examples=100)
    @given(notification_type=notification_type_strategy)
    def test_persistence_false_only_for_job_started_and_progress(
        self, notification_type: NotificationType
    ):
        """For any notification type, the persistence decision SHALL be true
        for all types except "job_started" and "job_progress".
        """
        persist = should_persist(notification_type)

        if notification_type in (NotificationType.JOB_STARTED, NotificationType.JOB_PROGRESS):
            assert persist is False
        else:
            assert persist is True


class TestRoutingTableCompleteness:
    """Tests for routing table completeness."""

    @settings(max_examples=100)
    @given(notification_type=notification_type_strategy)
    def test_routing_table_has_all_types(self, notification_type: NotificationType):
        """The routing table SHALL have a configuration for all notification types."""
        assert notification_type in ROUTING_TABLE

        config = ROUTING_TABLE[notification_type]
        assert isinstance(config.toast, bool)
        assert isinstance(config.notification_center, bool)
        assert isinstance(config.persist, bool)


class TestRealtimeChannelRespectPreferences:
    """Tests for realtime channel respecting user preferences."""

    @settings(max_examples=100)
    @given(
        notification_type=notification_type_strategy,
        realtime_enabled=st.booleans(),
    )
    def test_realtime_respects_preferences(
        self,
        notification_type: NotificationType,
        realtime_enabled: bool,
    ):
        """The realtime channel SHALL respect user preferences."""
        notification = make_notification(notification_type)
        preferences = make_preferences(realtime_enabled=realtime_enabled)

        channels = get_delivery_channels(notification, preferences)

        if realtime_enabled:
            assert "realtime" in channels
        else:
            assert "realtime" not in channels


class TestToastPreferenceGating:
    """WST-5: server-side toast eligibility via user preferences."""

    def _toasting_notification(self) -> Notification:
        # COMMENT_MENTION is (toast=True, center=True, persist=True) at NORMAL.
        return make_notification(NotificationType.COMMENT_MENTION, NotificationPriority.NORMAL)

    def test_toast_shown_when_enabled(self) -> None:
        prefs = NotificationPreferences(tenant_id="t", user_id="u", toast_enabled=True)
        channels = get_delivery_channels(self._toasting_notification(), prefs)
        assert "toast" in channels

    def test_toast_suppressed_when_master_disabled(self) -> None:
        prefs = NotificationPreferences(tenant_id="t", user_id="u", toast_enabled=False)
        channels = get_delivery_channels(self._toasting_notification(), prefs)
        assert "toast" not in channels
        # still lands in the center
        assert "notification_center" in channels

    def test_toast_suppressed_for_muted_type(self) -> None:
        prefs = NotificationPreferences(
            tenant_id="t",
            user_id="u",
            toast_enabled=True,
            toast_disabled_types=[NotificationType.COMMENT_MENTION],
        )
        channels = get_delivery_channels(self._toasting_notification(), prefs)
        assert "toast" not in channels

    def test_high_priority_still_honors_toast_optout(self) -> None:
        prefs = NotificationPreferences(tenant_id="t", user_id="u", toast_enabled=False)
        high = make_notification(NotificationType.COMMENT_MENTION, NotificationPriority.HIGH)
        channels = get_delivery_channels(high, prefs)
        assert "toast" not in channels

    def test_is_toast_enabled_helper(self) -> None:
        prefs = NotificationPreferences(
            tenant_id="t",
            user_id="u",
            toast_enabled=True,
            toast_disabled_types=[NotificationType.JOB_COMPLETED],
        )
        assert prefs.is_toast_enabled(NotificationType.COMMENT_MENTION)
        assert not prefs.is_toast_enabled(NotificationType.JOB_COMPLETED)
        prefs.toast_enabled = False
        assert not prefs.is_toast_enabled(NotificationType.COMMENT_MENTION)


def test_download_restore_started_is_kept_in_the_bell_without_a_toast():
    """A restore takes hours: the bell must still show it after a reload (no toast:
    the restore dialog already confirmed it). Pipeline starts stay unstored."""
    config = ROUTING_TABLE[NotificationType.DOWNLOAD_RESTORE_STARTED]
    assert should_persist(NotificationType.DOWNLOAD_RESTORE_STARTED)
    assert config.notification_center and not config.toast
    assert not should_persist(NotificationType.JOB_STARTED)


def test_integration_authorization_lost_is_toasted_and_kept_in_the_bell():
    """Connectors stop until an administrator reconnects: the bridge sends it HIGH
    priority (a toast), and the bell keeps it after a reload."""
    from ..models import derive_severity

    kind = NotificationType.INTEGRATION_AUTHORIZATION_LOST
    assert should_persist(kind)
    channels = get_delivery_channels(
        make_notification(kind, NotificationPriority.HIGH), make_preferences()
    )
    assert {"toast", "notification_center"} <= channels
    assert derive_severity(kind, NotificationPriority.HIGH) == "warning"
