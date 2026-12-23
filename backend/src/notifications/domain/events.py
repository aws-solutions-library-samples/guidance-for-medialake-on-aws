"""Notifications domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class NotificationRead:
    """Published when a notification is marked as read."""

    notification_id: str = ""
    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationRead", init=False)
    activity: ClassVar[None] = (
        None  # per-click personal inbox state change, noise on a tenant activity page
    )


@dataclass
class AllNotificationsRead:
    """Published when all notifications are marked as read."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="AllNotificationsRead", init=False)
    activity: ClassVar[None] = (
        None  # personal inbox housekeeping (mark-all-read), not tenant-level activity
    )


@dataclass
class NotificationDismissed:
    """Published when a notification is dismissed."""

    notification_id: str = ""
    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationDismissed", init=False)
    activity: ClassVar[None] = (
        None  # per-click personal inbox state change, noise on a tenant activity page
    )


@dataclass
class AllNotificationsDismissed:
    """Published when all notifications are dismissed (Clear All)."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="AllNotificationsDismissed", init=False)
    activity: ClassVar[None] = (
        None  # personal inbox housekeeping (clear-all), not tenant-level activity
    )


@dataclass
class NotificationPreferencesUpdated:
    """Published when user notification preferences change."""

    user_id: str = ""
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="NotificationPreferencesUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "notification_preferences",
        "resource_id": "user_id",
        "actor_id": "user_id",
    }


@dataclass
class TenantDataErased:
    """Erasure ack for the tenant cascade delete.

    Published by the notifications tenant-erasure worker once every notification row of a
    deleted tenant (the ``NOTIF#`` rows, their ``CLAIM#`` shadows, preferences and
    subscriptions) is gone. Audit's erasure verification waits for ``domain``.
    """

    tenant_id: str = ""
    domain: str = "notifications"
    items_deleted: int = 0
    erasure_contract_version: str = "1"
    #: The tenant is the aggregate: the erasure acks of one tenant stay in order.
    event_group_by: ClassVar[str | None] = "tenant_id"
    source: str = field(default="media-lake.notifications", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
