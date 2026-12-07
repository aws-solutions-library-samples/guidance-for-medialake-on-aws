"""Deliver one notification to one recipient — the single in-process path.

Bridges and the ``/send`` API call :func:`deliver` directly. There is no
``NotificationRequested`` bus event: an event-bus ingress would let any
``PutEvents`` holder plant a notification for any recipient in any tenant.

The delivery is idempotent on the deterministic notification id: the same
source event for the same recipient persists once, and a repeat is reported as
``DUPLICATE`` and pushes no second toast.

Transient failures (DynamoDB throttle, realtime publish) propagate to the
caller, which is a buffered consumer that retries the source record; the
idempotent write makes that retry safe. A request that can never be delivered
(``preferences`` say no, or the type is realtime-only) is a successful outcome,
not an error.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit

from models import Notification, NotificationRequest
from utils.channel_router import get_delivery_channels, should_persist
from utils.dynamodb import NotificationRepository, PreferencesRepository

logger = Logger(child=True)

_notification_repo: NotificationRepository | None = None
_preferences_repo: PreferencesRepository | None = None


def _notifications() -> NotificationRepository:
    global _notification_repo
    if _notification_repo is None:
        _notification_repo = NotificationRepository()
    return _notification_repo


def _preferences() -> PreferencesRepository:
    global _preferences_repo
    if _preferences_repo is None:
        _preferences_repo = PreferencesRepository()
    return _preferences_repo


class DeliveryOutcome(StrEnum):
    """What happened to one notification request."""

    DELIVERED = "delivered"  # persisted and/or pushed
    DUPLICATE = "duplicate"  # same effect already applied; nothing done
    FILTERED = "filtered"  # recipient disabled this type; nothing done


def deliver(request: NotificationRequest, *, metrics: Any = None) -> DeliveryOutcome:
    """Persist (idempotently) and push one notification for one recipient.

    Order: preferences → idempotent persist → realtime push. The push comes
    LAST and only after a NEW persist, so a retry of an already-applied effect
    cannot produce a second toast. A push failure after a successful persist is
    logged and counted but does not fail the delivery — the durable inbox is the
    record; the client polls it, so the user still sees the notification.

    Raises on a transient persistence failure so a buffered caller retries.
    """
    preferences = _preferences().get_preferences(request.tenant_id, request.recipient_user_id)

    if not preferences.is_type_enabled(request.notification_type):
        logger.info(
            "Notification type disabled for user",
            notification_type=request.notification_type.value,
            user_id=request.recipient_user_id,
        )
        _count(metrics, "NotificationsFiltered")
        return DeliveryOutcome.FILTERED

    notification = Notification.from_request(request)

    if should_persist(request.notification_type):
        created = _notifications().create(notification)
        if not created:
            logger.info(
                "Notification already applied; duplicate suppressed",
                notification_id=notification.notification_id,
            )
            _count(metrics, "NotificationsDeduplicated")
            return DeliveryOutcome.DUPLICATE
        logger.info(
            "Notification persisted",
            notification_id=notification.notification_id,
            notification_type=notification.type.value,
        )
        _count(metrics, "NotificationsPersisted")

    channels = get_delivery_channels(notification, preferences)
    if "realtime" in channels and preferences.realtime_enabled:
        _push_realtime(request, notification, channels, metrics)

    return DeliveryOutcome.DELIVERED


def _push_realtime(
    request: NotificationRequest, notification: Notification, channels: set[str], metrics: Any
) -> None:
    """Best-effort realtime toast on the recipient's personal channel (WST-4)."""
    from shared_utilities.events import publish_realtime

    payload = {
        "type": "notification",
        "notification": notification.model_dump(mode="json", exclude_none=True),
        "channels": list(channels),
    }
    try:
        event_id = publish_realtime(
            source="media-lake.notifications",
            tenant_id=request.tenant_id,
            channels=[f"notifications:user:{request.recipient_user_id}"],
            message_type="notification",
            payload=payload,
        )
    except Exception as e:  # noqa: BLE001 — never fail a persisted notification on push error
        logger.error("Failed to publish realtime notification", error=str(e))
        _count(metrics, "RealtimeNotificationErrors")
        return
    if event_id:
        _count(metrics, "RealtimeNotificationsPublished")
    else:
        # publish_realtime returns None when the bus is unconfigured: degraded,
        # not failed — the notification is persisted.
        _count(metrics, "RealtimeNotificationsSkipped")


def _count(metrics: Any, name: str) -> None:
    if metrics is not None:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=1)
