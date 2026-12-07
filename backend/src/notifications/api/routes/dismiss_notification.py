"""DELETE /notifications/{id} — Dismiss a notification."""

from datetime import datetime

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response, no_content_response
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError

from api.handler import app, require_end_user, tracer
from domain.events import AllNotificationsDismissed, NotificationDismissed
from utils.dynamodb import NotificationRepository

logger = Logger(child=True)
metrics = Metrics()
notification_repo = NotificationRepository()


@app.delete("/notifications")
@tracer.capture_method
def dismiss_all_notifications():
    """Dismiss all of the user's notifications (Clear All).

    Clears every notification from the user's center, or only those at or before
    ``?through=<ISO-8601>`` when given (the UI's undo window commits with the
    newest timestamp it showed, so arrivals during the window survive). Honors the
    ``NOTIFICATIONS_SOFT_DISMISS`` flag (hard delete by default; soft-dismiss
    when enabled). Either way list + unread-count exclude the cleared rows, so
    the panel empties.
    """
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Dismissing all notifications", extra={"user_id": user_id})

    through = app.current_event.get_query_string_value("through", None)
    if through is not None:
        try:
            datetime.fromisoformat(through.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BadRequestError("through must be an ISO-8601 timestamp") from exc

    dismissed = notification_repo.dismiss_all(ctx.tenant_id, user_id, through=through)
    metrics.add_metric(name="DismissAllNotifications", unit=MetricUnit.Count, value=1)

    publish_event(AllNotificationsDismissed(user_id=user_id))

    return json_response({"success": True, "dismissed": dismissed})


@app.delete("/notifications/<notification_id>")
@tracer.capture_method
def dismiss_notification(notification_id: str):
    """Dismiss one of the caller's notifications.

    404 when there is nothing to dismiss: an unknown id, another user's
    notification, or one already dismissed.
    """
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info(
        "Dismissing notification", extra={"user_id": user_id, "notification_id": notification_id}
    )
    metrics.add_metric(name="DismissNotification", unit=MetricUnit.Count, value=1)

    if not notification_repo.dismiss(ctx.tenant_id, user_id, notification_id):
        raise NotFoundError(f"Notification {notification_id} not found")

    publish_event(NotificationDismissed(notification_id=notification_id, user_id=user_id))

    return no_content_response()
