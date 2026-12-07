"""GET /notifications/unread-count — Get unread notification count."""

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response

from api.handler import app, require_end_user, tracer
from utils.dynamodb import NotificationRepository

logger = Logger(child=True)
metrics = Metrics()
notification_repo = NotificationRepository()


@app.get("/notifications/unread-count")
@tracer.capture_method
def get_unread_count():
    """Get count of unread notifications."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Getting unread count", extra={"user_id": user_id})
    metrics.add_metric(name="GetUnreadCount", unit=MetricUnit.Count, value=1)

    count = notification_repo.get_unread_count(ctx.tenant_id, user_id)
    return json_response({"count": count})


@app.get("/notifications/summary")
@tracer.capture_method
def get_summary():
    """Notification-center tab counts (total/unread + per severity)."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Getting notification summary", extra={"user_id": user_id})
    metrics.add_metric(name="GetNotificationSummary", unit=MetricUnit.Count, value=1)

    summary = notification_repo.get_summary(ctx.tenant_id, user_id)
    return json_response(summary)
