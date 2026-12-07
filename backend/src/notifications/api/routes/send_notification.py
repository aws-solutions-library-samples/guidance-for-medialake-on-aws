"""POST /notifications/send — Write a notification into a member's inbox."""

import os
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, NotFoundError
from shared_utilities.membership import MembershipStore, is_active

from api.handler import app, tracer
from api.models import SendNotificationRequest
from delivery import DeliveryOutcome, deliver
from models import Notification, NotificationRequest

logger = Logger(child=True)
metrics = Metrics()

#: The capability the edge enforces for this route; re-checked here so the
#: domain never relies on the authorizer alone (the route writes into OTHER
#: people's inboxes, unlike every other notifications route).
SEND_PERMISSION = "notifications:send"


@lru_cache(maxsize=1)
def _memberships() -> MembershipStore:
    import boto3

    return MembershipStore(boto3.resource("dynamodb").Table(os.environ["USERS_TABLE_NAME"]))


def _recipient_is_active_member(user_id: str, tenant_id: str) -> bool:
    row: dict[str, Any] | None = _memberships().get(user_id, tenant_id)
    return is_active(row)


@app.post("/notifications/send")
@tracer.capture_method
def send_notification():
    """Send a notification to an active member of the caller's tenant.

    One contract for every caller (user, service, API key):

    - the caller holds ``notifications:send`` (tenant administrators, via
      ``*:*``; no other system role);
    - the tenant is the caller's own, from the token, never from the body;
    - the recipient must be an active member of that tenant, else 404 — the same
      answer for "no such user" and "not in your tenant", so the route cannot be
      used to probe other tenants' user ids;
    - ``actionUrl`` must be an in-app path (validated on the request model).
    """
    ctx = get_current_context()
    if not ctx.has_permission(SEND_PERMISSION):
        raise ForbiddenError(f"Missing required permission: {SEND_PERMISSION}")
    if not ctx.tenant_id:
        raise ForbiddenError("notifications/send requires a tenant context")

    body = parse_request_body(app, SendNotificationRequest)

    if not _recipient_is_active_member(body.recipient_user_id, ctx.tenant_id):
        raise NotFoundError("Recipient not found")

    logger.info(
        "Sending notification via API",
        extra={"recipient_user_id": body.recipient_user_id, "type": body.notification_type},
    )
    metrics.add_metric(name="SendNotification", unit=MetricUnit.Count, value=1)

    request = NotificationRequest(
        tenant_id=ctx.tenant_id,
        recipient_user_id=body.recipient_user_id,
        notification_type=body.notification_type,
        # The caller's key is the source identity: same key + recipient + type
        # → same notification id → the second send is a no-op (ML-009).
        source_event_id=body.idempotency_key,
        source_event_time=body.occurred_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        title=body.title,
        body=body.body,
        priority=body.priority,
        action_url=body.action_url,
        metadata=body.metadata,
        group_key=body.group_key,
    )

    # Same in-process path the bridges use: preferences → idempotent persist →
    # realtime push.
    outcome = deliver(request, metrics=metrics)
    notification_id = Notification.from_request(request).notification_id

    if outcome is DeliveryOutcome.FILTERED:
        return json_response({"delivered": False, "reason": "disabled_by_user"})

    # ``json_response()`` converts snake_case dict keys to camelCase at
    # the API boundary, so the wire payload remains ``{"notificationId": ...}``.
    return json_response(
        {
            "notification_id": notification_id,
            "delivered": True,
            "duplicate": outcome is DeliveryOutcome.DUPLICATE,
        }
    )
