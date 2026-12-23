"""
Notification Types

Type definitions for the notification system.

Domain/storage models inherit from ``shared_utilities.models.InternalModel``
so they use pure snake_case everywhere (Python attributes == DynamoDB keys
== internal JSON handoff keys). The camelCase translation happens at the
HTTP API boundary via ``json_response()``'s built-in snake→camel conversion
(for dict payloads) or via ``BaseResponse`` subclasses (for Pydantic wire
models).

"""

import uuid
from enum import StrEnum
from typing import Any

from pydantic import Field, StrictStr, model_validator
from shared_utilities.models import InternalModel


class NotificationType(StrEnum):
    """Supported notification types."""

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
    #: An entity view the recipient published is no longer what readers see —
    #: emitted by the entity-views bridge on a supersede (a re-adopt
    #: takes an upstream template release over a tenant's own published view).
    #: Its own member rather than SYSTEM_ANNOUNCEMENT: the notification centre
    #: filters by type, and an announcement is something the platform says to
    #: everyone, where this is a fact about one person's work.
    ENTITY_VIEW_SUPERSEDED = "entity_view_superseded"
    #: Archived files of a download the recipient started are being restored (hours).
    #: Its own member rather than JOB_STARTED, which is never persisted: a restore is
    #: long enough that the bell must still say so after a reload.
    DOWNLOAD_RESTORE_STARTED = "download_restore_started"
    #: The recipient (directly, or as a member of a team) was granted access to a
    #: collection. Its own member rather than ASSET_SHARED so the preference
    #: card can mute grants without muting asset shares.
    COLLECTION_GRANTED = "collection_granted"
    #: An OAuth integration can no longer renew its sign-in; its connectors will stop
    #: working until an administrator reconnects it. Emitted to each tenant administrator
    #: by the integration-authorization bridge.
    INTEGRATION_AUTHORIZATION_LOST = "integration_authorization_lost"
    #: A message a pipeline step (the send-notification node) sent to a person or a team.
    #: Its own member so each person can turn pipeline messages off without muting anything else.
    PIPELINE_MESSAGE = "pipeline_message"


class NotificationPriority(StrEnum):
    """Notification priority levels.

    - LOW: Never shows toast, notification center only
    - NORMAL: Default routing based on type
    - HIGH: Always shows toast regardless of type

    """

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class NotificationSeverity(StrEnum):
    """Visual/priority severity for the notification center + toasts.

    A first-class dimension the UI filters and colors by (Critical / Warnings /
    Success / Info tabs). Producers may set it explicitly; when omitted the
    router derives it from ``type`` + ``priority`` so existing producers need no
    change (see :func:`derive_severity`).
    """

    CRITICAL = "critical"
    WARNING = "warning"
    SUCCESS = "success"
    INFO = "info"


class NotificationActionKind(StrEnum):
    """Kind of inline action a notification can carry.

    - NAVIGATE: open a URL/route (View / View Details).
    - DISMISS: dismiss the notification (client-side).

    There is deliberately no ``retry``: it would let a notification carry an
    arbitrary event that the recipient's click republished to the bus under the
    recipient's identity (a confused deputy).
    """

    NAVIGATE = "navigate"
    DISMISS = "dismiss"


class NotificationAction(InternalModel):
    """A single inline action button on a notification.

    Producer-supplied CTAs. ``navigate`` uses ``url``. An action carries no
    executable payload of any kind.
    """

    id: str
    label: str
    kind: NotificationActionKind
    url: str | None = None


# Type → default severity. HIGH-priority items escalate INFO/SUCCESS to CRITICAL
# so an urgent event reads as critical even for a normally-informational type.
_TYPE_SEVERITY: dict[str, NotificationSeverity] = {
    "job_failed": NotificationSeverity.CRITICAL,
    "approval_rejected": NotificationSeverity.CRITICAL,
    "job_completed": NotificationSeverity.SUCCESS,
    "approval_granted": NotificationSeverity.SUCCESS,
    "approval_requested": NotificationSeverity.WARNING,
    "entity_view_superseded": NotificationSeverity.WARNING,
    "comment_mention": NotificationSeverity.INFO,
    "comment_added": NotificationSeverity.INFO,
    "asset_shared": NotificationSeverity.INFO,
    "system_announcement": NotificationSeverity.INFO,
    "job_started": NotificationSeverity.INFO,
    "download_restore_started": NotificationSeverity.INFO,
    "collection_granted": NotificationSeverity.INFO,
    "integration_authorization_lost": NotificationSeverity.WARNING,
    "job_progress": NotificationSeverity.INFO,
    "pipeline_message": NotificationSeverity.INFO,
}


def derive_severity(
    notification_type: "NotificationType | str",
    priority: "NotificationPriority | str",
) -> NotificationSeverity:
    """Derive a default severity from a notification's type + priority.

    Keeps existing producers working (they emit type + priority, not severity):
    map the type to a base severity, then let a HIGH priority escalate a
    non-negative base to CRITICAL.
    """
    base = _TYPE_SEVERITY.get(str(notification_type), NotificationSeverity.INFO)
    if str(priority) == "high" and base in (
        NotificationSeverity.INFO,
        NotificationSeverity.SUCCESS,
    ):
        return NotificationSeverity.CRITICAL
    return base


#: Fixed namespace for notification effect keys. Never change it: every stored
#: notification id derives from it, so a change would make every retry a dup.
EFFECT_KEY_NAMESPACE = uuid.UUID("6f1c2b8e-3a4d-4f6e-9b2a-7c5d1e0f8a3b")


def effect_key(
    tenant_id: str,
    source_event_id: str,
    recipient_user_id: str,
    notification_type: "NotificationType | str",
) -> str:
    """The one id for one intended notification effect.

    ``uuid5`` over ``(tenant, source event, recipient, type)`` with a fixed
    namespace. The recipient is REQUIRED in the key because one source event
    fans out to many people; a key without it would collapse them into one row.
    The separator is a byte that cannot appear in any component, so
    ``("a","bc")`` and ``("ab","c")`` cannot collide.
    """
    if not (tenant_id and source_event_id and recipient_user_id):
        raise ValueError("effect_key requires tenant_id, source_event_id and recipient_user_id")
    canonical = "\x1f".join((tenant_id, source_event_id, recipient_user_id, str(notification_type)))
    return str(uuid.uuid5(EFFECT_KEY_NAMESPACE, canonical))


class NotificationRequest(InternalModel):
    """Standardized notification request from any service.

    The in-process input to :func:`delivery.deliver`, built by every bridge
    and the ``/send`` route. Inherits from ``InternalModel`` so every field is
    snake_case.

    """

    #: Contract version of this event shape. Consumers must accept every version
    #: that can still be in a queue, DLQ or retained bus.
    schema_version: int = 1
    #: Tenant that owns the recipient's inbox; scopes the stored row's
    #: partition key. Required so no notification is written without a tenant.
    #: ``StrictStr``: a producer that puts a dict or number where an id belongs
    #: must be refused, not stringified into a partition key.
    tenant_id: StrictStr = Field(min_length=1, max_length=256, pattern=r"^[^#\s]+$")
    recipient_user_id: StrictStr = Field(min_length=1, max_length=256, pattern=r"^[^#\s]+$")
    notification_type: NotificationType
    #: The ORIGINAL incoming EventBridge envelope id the bridge translated. It is
    #: the stable identity of the source occurrence and is what makes a retry or
    #: replay produce the SAME notification instead of a duplicate. Mandatory: a
    #: request without it must be dead-lettered, never guessed — a bridge that
    #: republishes after a partial fan-out mints a new envelope id, so falling
    #: back to that id would change the key and let duplicates through.
    source_event_id: str
    #: The source event's own timestamp; the notification's visible time. Stable
    #: across retries, unlike processing time, so the sort key is deterministic.
    source_event_time: str
    title: str
    body: str
    priority: NotificationPriority = NotificationPriority.NORMAL
    severity: NotificationSeverity | None = None
    action_url: str | None = None
    actions: list[NotificationAction] | None = None
    metadata: dict[str, Any] | None = None
    group_key: str | None = None


class Notification(InternalModel):
    """Notification entity stored in DynamoDB.

    All field names are snake_case and match the DynamoDB attribute
    names one-to-one, which is why ``NotificationRepository`` no longer
    needs a case-mapping step on read or write.

    """

    notification_id: str
    tenant_id: str
    user_id: str
    type: NotificationType
    title: str
    body: str
    priority: NotificationPriority
    read: bool
    #: Optional on the row so legacy items (persisted before severity existed)
    #: still validate; a model validator backfills it from type+priority on read.
    severity: NotificationSeverity | None = None
    #: The source event's time (greenfield: the ``created_at`` dual-write and its
    #: read alias are gone; there are no legacy rows to tolerate).
    timestamp: str
    action_url: str | None = None
    actions: list[NotificationAction] | None = None
    metadata: dict[str, Any] | None = None
    group_key: str | None = None

    @model_validator(mode="after")
    def _backfill_severity(self) -> "Notification":
        """Derive severity from type+priority for legacy rows that lack it."""
        if self.severity is None:
            object.__setattr__(self, "severity", derive_severity(self.type, self.priority))
        return self

    @classmethod
    def from_request(cls, request: NotificationRequest) -> "Notification":
        """Create a Notification from a NotificationRequest.

        The id is DETERMINISTIC: the same source event, for the same recipient
        and type, in the same tenant, always yields the same notification id.
        That is what lets the repository's conditional write turn a retry,
        redrive or replay into a no-op instead of a second bell (ML-009). The
        timestamp is the source event's time, not now(), for the same reason —
        the sort key must not move between attempts.

        **Notification Round-Trip Serialization**
        """
        return cls(
            notification_id=effect_key(
                request.tenant_id,
                request.source_event_id,
                request.recipient_user_id,
                request.notification_type,
            ),
            tenant_id=request.tenant_id,
            user_id=request.recipient_user_id,
            type=request.notification_type,
            title=request.title,
            body=request.body,
            priority=request.priority,
            read=False,
            severity=request.severity
            or derive_severity(request.notification_type, request.priority),
            timestamp=request.source_event_time,
            action_url=request.action_url,
            actions=request.actions,
            metadata=request.metadata,
            group_key=request.group_key,
        )


class SubscriptionTopic(StrEnum):
    """Opt-in topics a user can subscribe to.

    Subscriptions decouple notification *delivery* from notification
    *production*: a user opts into a topic, and any time the bridge
    publishes that topic a ``NotificationRequested`` event is fanned
    out to every subscriber regardless of who triggered it.

    Today's catalog covers the pipeline lifecycle. Add new values here
    when new bridges (assets, integrations, …) come online — the
    subscription repository is topic-agnostic.
    """

    PIPELINE_CREATED = "pipeline.created"
    PIPELINE_DEPLOYED = "pipeline.deployed"
    PIPELINE_FAILED = "pipeline.failed"


class Subscription(InternalModel):
    """User opt-in for a notification topic.

    Stored alongside notifications and connections in the single-table
    notifications DDB. The ``tenant_id`` carried on the row (and mirrored
    onto ``GSI1PK``) is what scopes a topic broadcast — a subscriber of
    ``pipeline.deployed`` only ever hears about deployments inside their
    own tenant.
    """

    user_id: str
    tenant_id: str
    topic: SubscriptionTopic
    created_at: str


class NotificationPreferences(InternalModel):
    """User notification preferences."""

    tenant_id: str
    user_id: str
    disabled_types: list[NotificationType] = Field(default_factory=list)
    realtime_enabled: bool = True
    #: Master switch for ephemeral toast popups. When False, no toast is
    #: ever shown; the notification still lands in the center if it persists.
    toast_enabled: bool = True
    #: Types for which toast is suppressed even when ``toast_enabled`` is True —
    #: e.g. mute noisy ``job_*`` toasts while keeping them in the center.
    toast_disabled_types: list[NotificationType] = Field(default_factory=list)
    email_enabled: bool = True  # Future
    push_enabled: bool = True  # Future

    @classmethod
    def default(cls, tenant_id: str, user_id: str) -> "NotificationPreferences":
        """Create default preferences (all enabled)."""
        return cls(tenant_id=tenant_id, user_id=user_id)

    def is_type_enabled(self, notification_type: NotificationType) -> bool:
        """Check if a notification type is enabled for this user."""
        return notification_type not in self.disabled_types

    def is_toast_enabled(self, notification_type: NotificationType) -> bool:
        """Whether a toast may be shown for this type given the user's prefs.

        Gated by the master ``toast_enabled`` switch AND the per-type
        ``toast_disabled_types`` mute list. This is authoritative:
        the router applies it server-side so toast eligibility no longer depends
        on the client guessing.
        """
        return self.toast_enabled and notification_type not in self.toast_disabled_types
