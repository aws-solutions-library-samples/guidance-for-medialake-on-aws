"""Notification and WebSocket constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Notification System Constants
# =============================================================================


class Notifications:
    """Notification system related constants."""

    # Table name
    TABLE_NAME = "notifications"

    @staticmethod
    def event_bus_name(resource_prefix: str) -> str:
        """Return the notification event bus name using the config prefix.

        Args:
            resource_prefix: Resource prefix from config (e.g., "ml2")

        Returns:
            Event bus name, e.g. "ml2-notifications"
        """
        return f"{resource_prefix}-notifications"

    # Default TTL for notifications (in days)
    DEFAULT_TTL_DAYS = 10

    # Connection TTL (in hours)
    CONNECTION_TTL_HOURS = 24

    # Notification types
    class Types:
        """Notification type constants."""

        JOB_STARTED = "job_started"
        JOB_PROGRESS = "job_progress"
        JOB_COMPLETED = "job_completed"
        JOB_FAILED = "job_failed"
        COMMENT_ADDED = "comment_added"
        COMMENT_MENTION = "comment_mention"
        APPROVAL_REQUESTED = "approval_requested"
        APPROVAL_GRANTED = "approval_granted"
        APPROVAL_REJECTED = "approval_rejected"
        ASSET_SHARED = "asset_shared"
        SYSTEM_ANNOUNCEMENT = "system_announcement"
        PIPELINE_MESSAGE = "pipeline_message"

        @classmethod
        def all_types(cls) -> list[str]:
            """Return all notification types for validation."""
            return [
                cls.JOB_STARTED,
                cls.JOB_PROGRESS,
                cls.JOB_COMPLETED,
                cls.JOB_FAILED,
                cls.COMMENT_ADDED,
                cls.COMMENT_MENTION,
                cls.APPROVAL_REQUESTED,
                cls.APPROVAL_GRANTED,
                cls.APPROVAL_REJECTED,
                cls.ASSET_SHARED,
                cls.SYSTEM_ANNOUNCEMENT,
                cls.PIPELINE_MESSAGE,
            ]

        @classmethod
        def is_valid(cls, notification_type: str) -> bool:
            """Check if a notification type is valid."""
            return notification_type in cls.all_types()

    # Priority levels
    class Priority:
        """Notification priority constants."""

        LOW = "low"
        NORMAL = "normal"
        HIGH = "high"

        @classmethod
        def all_priorities(cls) -> list[str]:
            """Return all priority levels for validation."""
            return [cls.LOW, cls.NORMAL, cls.HIGH]

    # Channel routing configuration
    # Defines which channels each notification type uses by default
    # Format: {type: {"toast": bool, "center": bool, "persist": bool}}
    class ChannelRouting:
        """Default channel routing for notification types.

        - toast: Show ephemeral toast notification
        - center: Show in notification center
        - persist: Store in database
        """

        ROUTING_TABLE: dict[str, dict[str, bool]] = {
            "job_started": {"toast": False, "center": False, "persist": False},
            "job_progress": {"toast": False, "center": False, "persist": False},
            "job_completed": {"toast": True, "center": True, "persist": True},
            "job_failed": {"toast": True, "center": True, "persist": True},
            "comment_added": {"toast": False, "center": True, "persist": True},
            "comment_mention": {"toast": True, "center": True, "persist": True},
            "approval_requested": {"toast": True, "center": True, "persist": True},
            "approval_granted": {"toast": True, "center": True, "persist": True},
            "approval_rejected": {"toast": True, "center": True, "persist": True},
            "asset_shared": {"toast": False, "center": True, "persist": True},
            "system_announcement": {"toast": True, "center": True, "persist": True},
            "pipeline_message": {"toast": False, "center": True, "persist": True},
        }

        @classmethod
        def should_persist(cls, notification_type: str) -> bool:
            """Check if notification type should be persisted to database."""
            config = cls.ROUTING_TABLE.get(notification_type, {})
            return config.get("persist", True)

        @classmethod
        def should_show_toast(cls, notification_type: str) -> bool:
            """Check if notification type should show toast by default."""
            config = cls.ROUTING_TABLE.get(notification_type, {})
            return config.get("toast", False)

        @classmethod
        def should_show_in_center(cls, notification_type: str) -> bool:
            """Check if notification type should appear in notification center."""
            config = cls.ROUTING_TABLE.get(notification_type, {})
            return config.get("center", True)

    class SSMPaths:
        """SSM parameter paths for notification resources."""

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for notifications table name."""
            return f"/{resource_prefix}/{environment}/notifications/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for notifications table ARN."""
            return f"/{resource_prefix}/{environment}/notifications/table-arn"

        @staticmethod
        def event_bus_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for notification event bus name."""
            return f"/{resource_prefix}/{environment}/notifications/event-bus-name"

        @staticmethod
        def event_bus_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for notification event bus ARN."""
            return f"/{resource_prefix}/{environment}/notifications/event-bus-arn"

        @staticmethod
        def websocket_endpoint(resource_prefix: str, environment: str) -> str:
            """Get SSM path for WebSocket API endpoint."""
            return f"/{resource_prefix}/{environment}/notifications/websocket-endpoint"

        @staticmethod
        def websocket_api_id(resource_prefix: str, environment: str) -> str:
            """Get SSM path for WebSocket API ID."""
            return f"/{resource_prefix}/{environment}/notifications/websocket-api-id"

        @staticmethod
        def rest_api_endpoint(resource_prefix: str, environment: str) -> str:
            """Get SSM path for REST API endpoint."""
            return f"/{resource_prefix}/{environment}/notifications/rest-api-endpoint"


class WebSocket:
    """WebSocket related constants."""

    # Heartbeat interval (in seconds)
    HEARTBEAT_INTERVAL_SECONDS = 30

    # Reconnection settings
    RECONNECT_BASE_DELAY_MS = 1000
    RECONNECT_MAX_DELAY_MS = 30000

    # Route keys
    CONNECT_ROUTE = "$connect"
    DISCONNECT_ROUTE = "$disconnect"
    DEFAULT_ROUTE = "$default"

    # Message types
    class MessageTypes:
        """WebSocket message type constants."""

        NOTIFICATION = "notification"
        HEARTBEAT = "heartbeat"
        SUBSCRIBE = "subscribe"
