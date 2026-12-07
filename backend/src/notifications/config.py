"""
Notification Lambda Configuration

Environment variable configuration for notification lambdas.

"""

import os


class Config:
    """Configuration loaded from environment variables."""

    # DynamoDB table name
    TABLE_NAME: str = os.environ.get("NOTIFICATIONS_TABLE_NAME", "")

    # Default TTL in days
    TTL_DAYS: int = int(os.environ.get("NOTIFICATION_TTL_DAYS", "10"))
    #: How long an idempotency claim outlives its notification row. Must cover
    #: every path that can re-deliver the source event: main-queue retention
    #: (<= 14d), DLQ retention (14d) and any replay window. 30 days by default.
    CLAIM_TTL_DAYS: int = int(os.environ.get("NOTIFICATION_CLAIM_TTL_DAYS", "30"))

    # Connection TTL in hours
    CONNECTION_TTL_HOURS: int = int(os.environ.get("CONNECTION_TTL_HOURS", "24"))

    # EventBridge event bus name (used by the router to publish realtime envelopes)
    EVENT_BUS_NAME: str = os.environ.get("EVENT_BUS_NAME", "")

    # Dismiss semantics (WST-5). Default: hard delete. When enabled, ``dismiss``
    # instead marks the row ``dismissed`` with a ``dismissed_at`` timestamp
    # (retained for audit); list/unread-count exclude dismissed rows.
    SOFT_DISMISS: bool = os.environ.get("NOTIFICATIONS_SOFT_DISMISS", "false").lower() == "true"
