"""
Channel Router Utility

Determines notification routing based on type and priority.

"""

from dataclasses import dataclass

from models import Notification, NotificationPreferences, NotificationPriority, NotificationType


@dataclass
class RoutingConfig:
    """Routing configuration for a notification type."""

    toast: bool
    notification_center: bool
    persist: bool


# Routing table matching frontend implementation
ROUTING_TABLE = {
    NotificationType.JOB_STARTED: RoutingConfig(
        toast=False, notification_center=False, persist=False
    ),
    NotificationType.JOB_PROGRESS: RoutingConfig(
        toast=False, notification_center=False, persist=False
    ),
    NotificationType.JOB_COMPLETED: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    NotificationType.JOB_FAILED: RoutingConfig(toast=True, notification_center=True, persist=True),
    NotificationType.COMMENT_ADDED: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
    NotificationType.COMMENT_MENTION: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    NotificationType.APPROVAL_REQUESTED: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    NotificationType.APPROVAL_GRANTED: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    NotificationType.APPROVAL_REJECTED: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    NotificationType.ASSET_SHARED: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
    NotificationType.SYSTEM_ANNOUNCEMENT: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    # A supersede is news, not an interruption: the recipient is a view AUTHOR
    # who is very likely mid-task in another part of the product, and the action
    # (inspect the diff, roll back) is not urgent. Notification centre + persist,
    # no toast — same tier as ASSET_SHARED.
    NotificationType.ENTITY_VIEW_SUPERSEDED: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
    # A restore runs for minutes to hours: the bell keeps it (persisted) so the user can
    # see it is still under way. No toast: the restore dialog already confirmed it.
    NotificationType.DOWNLOAD_RESTORE_STARTED: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
    # Being given access is news, not an interruption: bell only, like ASSET_SHARED.
    NotificationType.COLLECTION_GRANTED: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
    # Connectors stop syncing until an administrator reconnects: toast (the bridge sends
    # HIGH priority) plus the notification centre, kept until dismissed.
    NotificationType.INTEGRATION_AUTHORIZATION_LOST: RoutingConfig(
        toast=True, notification_center=True, persist=True
    ),
    # A message from a pipeline step is news, not an interruption: bell only (a HIGH
    # priority send still toasts).
    NotificationType.PIPELINE_MESSAGE: RoutingConfig(
        toast=False, notification_center=True, persist=True
    ),
}


def should_persist(notification_type: NotificationType) -> bool:
    """Determine if a notification type should be persisted.

    **Notification Persistence Determination**

    Args:
        notification_type: The notification type

    Returns:
        True if the notification should be persisted
    """
    config = ROUTING_TABLE.get(notification_type)
    if config is None:
        return True  # Default to persist for unknown types
    return config.persist


def get_delivery_channels(
    notification: Notification, preferences: NotificationPreferences
) -> set[str]:
    """Determine which channels a notification should be delivered to.

    **Properties 9, 10, 11**

    Args:
        notification: The notification to route
        preferences: User's notification preferences

    Returns:
        Set of channel names ('toast', 'notification_center', 'realtime')
    """
    channels: set[str] = set()
    config = ROUTING_TABLE.get(notification.type)

    # Toast eligibility is authoritative here: the user's master
    # ``toast_enabled`` switch and per-type ``toast_disabled_types`` mute list
    # gate whether a toast may ever be added below, regardless of routing/priority.
    toast_allowed = preferences.is_toast_enabled(notification.type)

    if config is None:
        # Default routing for unknown types
        channels.add("notification_center")
        if preferences.realtime_enabled:
            channels.add("realtime")
        return channels

    # Priority overrides
    if notification.priority == NotificationPriority.HIGH:
        # High priority shows toast — but an explicit user toast opt-out wins.
        if toast_allowed:
            channels.add("toast")
        if config.notification_center:
            channels.add("notification_center")
        if preferences.realtime_enabled:
            channels.add("realtime")
        return channels

    if notification.priority == NotificationPriority.LOW:
        # Low priority never shows toast
        if config.notification_center:
            channels.add("notification_center")
        if preferences.realtime_enabled:
            channels.add("realtime")
        return channels

    # Normal priority: use default routing
    if config.toast and toast_allowed:
        channels.add("toast")
    if config.notification_center:
        channels.add("notification_center")
    if preferences.realtime_enabled:
        channels.add("realtime")

    return channels
