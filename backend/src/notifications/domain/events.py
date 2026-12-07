"""Notifications domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field


@dataclass
class NotificationCreated:
    """Published when a new notification is queued."""

    notification_id: str = ""
    user_id: str = ""
    notification_type: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationCreated", init=False)


@dataclass
class NotificationRead:
    """Published when a notification is marked as read."""

    notification_id: str = ""
    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationRead", init=False)


@dataclass
class AllNotificationsRead:
    """Published when all notifications are marked as read."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="AllNotificationsRead", init=False)


@dataclass
class NotificationDismissed:
    """Published when a notification is dismissed."""

    notification_id: str = ""
    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationDismissed", init=False)


@dataclass
class AllNotificationsDismissed:
    """Published when all notifications are dismissed (Clear All)."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="AllNotificationsDismissed", init=False)


@dataclass
class NotificationPreferencesUpdated:
    """Published when user notification preferences change."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationPreferencesUpdated", init=False)
