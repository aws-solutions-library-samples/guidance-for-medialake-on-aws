"""GET /notifications — List user notifications."""

from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, paginated_response

from api.handler import app, require_end_user, tracer
from utils.dynamodb import NotificationRepository

logger = Logger(child=True)
metrics = Metrics()
notification_repo = NotificationRepository()


@app.get("/notifications")
@tracer.capture_method
def list_notifications(
    page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
    read: str | None = Query(default=None, description="Filter by read status (true/false)"),
    type: str | None = Query(default=None, alias="type", description="Filter by notification type"),
):
    """List user's notifications."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Listing notifications", extra={"user_id": user_id, "page_size": page_size})
    metrics.add_metric(name="ListNotifications", unit=MetricUnit.Count, value=1)

    filters: dict[str, Any] = {"limit": page_size}
    if cursor:
        filters["cursor"] = cursor
    if read is not None:
        filters["read"] = read.lower() == "true"
    if type:
        filters["type"] = type

    result = notification_repo.list_notifications(ctx.tenant_id, user_id, filters)

    items = result.get("items", [])
    next_cursor = result.get("next_cursor")
    has_more = next_cursor is not None

    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
    )
