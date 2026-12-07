"""Mark notification(s) as read routes."""

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError

from api.handler import app, require_end_user, tracer
from domain.events import AllNotificationsRead, NotificationRead
from utils.dynamodb import NotificationRepository

logger = Logger(child=True)
metrics = Metrics()
notification_repo = NotificationRepository()


@app.patch("/notifications/<notification_id>/read")
@tracer.capture_method
def mark_as_read(notification_id: str):
    """Mark one of the caller's notifications as read.

    404 when the caller has no such notification (unknown id, another user's, or
    dismissed). Marking an already-read notification read again is a 200.
    """
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Marking as read", extra={"user_id": user_id, "notification_id": notification_id})
    metrics.add_metric(name="MarkAsRead", unit=MetricUnit.Count, value=1)

    if not notification_repo.mark_as_read(ctx.tenant_id, user_id, notification_id):
        raise NotFoundError(f"Notification {notification_id} not found")

    publish_event(NotificationRead(notification_id=notification_id, user_id=user_id))

    return json_response({"success": True})


@app.patch("/notifications/read-all")
@tracer.capture_method
def mark_all_as_read():
    """Mark all notifications as read."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Marking all as read", extra={"user_id": user_id})
    metrics.add_metric(name="MarkAllAsRead", unit=MetricUnit.Count, value=1)

    notification_repo.mark_all_as_read(ctx.tenant_id, user_id)

    publish_event(AllNotificationsRead(user_id=user_id))

    return json_response({"success": True})
