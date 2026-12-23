"""Pydantic models for the Notifications API.

Provides:

* ``BaseRequest`` subclasses for incoming payload validation (accept
  camelCase on the wire, expose snake_case attributes to handlers).
* ``BaseResponse`` subclasses for outgoing payloads (accept snake_case
  field names from the storage/domain layer, emit camelCase on the
  wire via ``by_alias=True`` in ``json_response``).
"""

from typing import Any

from pydantic import Field, field_validator, model_validator
from shared_utilities.models import BaseRequest, BaseResponse

from models import NotificationPriority, NotificationType

# ---------------------------------------------------------------------------
# Request models (BaseRequest — camelCase on the wire → snake_case fields)
# ---------------------------------------------------------------------------


class SendNotificationRequest(BaseRequest):
    """Request body for POST /notifications/send.

    Writes one notification into each recipient's inbox. There is no ``tenantId``: the
    notification lands in the caller's own tenant, taken from the token, so a
    caller cannot address another tenant's inboxes. An unknown field is a 400.

    Recipients are people (``recipientUserIds``) and teams (``recipientTeamIds``), at least
    one of the two. The route expands the teams and sends once per distinct person.
    """

    # shortcut: the lists are capped at 1000 users and 100 teams to bound the request;
    # the recipient limit itself (``max_recipients``) is checked after teams are expanded.
    recipient_user_ids: list[str] = Field(
        default_factory=list, max_length=1000, description="Target user IDs"
    )
    recipient_team_ids: list[str] = Field(
        default_factory=list, max_length=100, description="Target team IDs, expanded to members"
    )
    #: The most distinct people one call may reach, after teams are expanded and duplicates
    #: removed. Over it the call answers 422 and sends nothing. Absent means 200.
    max_recipients: int | None = Field(
        default=None, ge=1, le=200, description="Most recipients this call may reach"
    )
    notification_type: NotificationType = Field(..., description="Type of notification")
    #: The caller's stable id for the occurrence this notification is about (a job
    #: id, an event id). Sending the same key twice for the same recipient and
    #: type yields ONE notification (ML-009) — exactly the retry-safety a service
    #: caller wants. Required: a caller that cannot name the occurrence cannot
    #: be retried safely, and we will not guess.
    idempotency_key: str = Field(
        ..., min_length=1, max_length=256, description="Caller's stable id for this occurrence"
    )
    occurred_at: str | None = Field(
        default=None,
        description="When the occurrence happened (ISO-8601). Defaults to now; sets the visible time.",
    )
    title: str = Field(..., min_length=1, max_length=500, description="Notification title")
    body: str = Field(..., min_length=1, max_length=5000, description="Notification body text")
    priority: NotificationPriority = Field(
        default=NotificationPriority.NORMAL, description="Notification priority level"
    )
    action_url: str | None = Field(
        default=None,
        description="In-app path the notification links to, e.g. /assets/a-1",
        max_length=2048,
    )
    metadata: dict[str, Any] | None = Field(default=None, description="Additional metadata")
    group_key: str | None = Field(
        default=None, description="Grouping key for notification batching"
    )

    @field_validator("recipient_user_ids", "recipient_team_ids")
    @classmethod
    def _ids_are_not_blank(cls, value: list[str]) -> list[str]:
        if any(not item or not item.strip() for item in value):
            raise ValueError("ids must not be blank")
        return value

    @model_validator(mode="after")
    def _has_a_recipient(self) -> "SendNotificationRequest":
        if not self.recipient_user_ids and not self.recipient_team_ids:
            raise ValueError("recipientUserIds or recipientTeamIds must name at least one")
        return self

    @field_validator("action_url")
    @classmethod
    def _action_url_is_in_app(cls, value: str | None) -> str | None:
        """Only an in-app path: a link a recipient cannot tell apart from the
        product's own must never leave the product. Rejects schemes
        (``https:``, ``javascript:``), protocol-relative ``//host`` and the
        ``/\\host`` form browsers normalise to it."""
        if value is None:
            return None
        if (
            not value.startswith("/")
            or value.startswith("//")
            or "\\" in value
            or ":" in value.split("?", 1)[0].split("#", 1)[0]
            or any(ord(ch) < 0x20 for ch in value)
        ):
            raise ValueError("actionUrl must be an in-app path starting with '/'")
        return value


class MarkReadRequest(BaseRequest):
    """Request body for batch mark-as-read operations.

    Accepts a list of notification IDs to mark as read in a single request.
    """

    notification_ids: list[str] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="List of notification IDs to mark as read",
    )


class UpdatePreferencesRequest(BaseRequest):
    """Request body for PATCH /notifications/preferences.

    Every field is optional — only fields present in the body are
    applied on top of the stored preferences.
    """

    disabled_types: list[NotificationType] | None = Field(
        default=None, description="Notification types to disable"
    )
    realtime_enabled: bool | None = Field(
        default=None, description="Whether realtime (WebSocket) delivery is enabled"
    )
    toast_enabled: bool | None = Field(
        default=None, description="Master switch for ephemeral toast popups"
    )
    toast_disabled_types: list[NotificationType] | None = Field(
        default=None, description="Types for which toast is suppressed (kept in center)"
    )
    email_enabled: bool | None = Field(
        default=None, description="Whether email delivery is enabled (reserved)"
    )
    push_enabled: bool | None = Field(
        default=None, description="Whether push delivery is enabled (reserved)"
    )


# ---------------------------------------------------------------------------
# Response models (BaseResponse — snake_case fields → camelCase on the wire)
# ---------------------------------------------------------------------------


class NotificationResponse(BaseResponse):
    """Wire-format response for a single notification."""

    notification_id: str
    user_id: str
    type: NotificationType
    title: str
    body: str
    priority: NotificationPriority
    read: bool
    timestamp: str
    action_url: str | None = None
    metadata: dict[str, Any] | None = None
    group_key: str | None = None


class NotificationPreferencesResponse(BaseResponse):
    """Wire-format response for user notification preferences."""

    user_id: str
    disabled_types: list[NotificationType] = Field(default_factory=list)
    realtime_enabled: bool = True
    toast_enabled: bool = True
    toast_disabled_types: list[NotificationType] = Field(default_factory=list)
    email_enabled: bool = True
    push_enabled: bool = True


class UnreadCountResponse(BaseResponse):
    """Response body for GET /notifications/unread-count."""

    count: int
