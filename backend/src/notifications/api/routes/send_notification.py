"""POST /notifications/send — Write a notification into a member's inbox."""

import os
from datetime import UTC, datetime
from functools import lru_cache

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.directory import list_team_member_ids
from shared_utilities.exceptions import ForbiddenError, MediaLakeError
from shared_utilities.membership import MembershipStore, is_active

from api.handler import app, tracer
from api.models import SendNotificationRequest
from delivery import DeliveryOutcome, deliver
from models import NotificationRequest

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


#: What the route accepts when the caller sends no ``maxRecipients``.
DEFAULT_MAX_RECIPIENTS = 200

#: The caller name the directory lookup signs with (see ``shared_utilities.directory``).
_SOURCE_SERVICE = "NotificationsService"


def _recipients(body: SendNotificationRequest, tenant_id: str) -> list[str]:
    """The distinct people the call addresses: the listed users, then each team's members.

    First-seen order, so the answer reads the way the request was written. A team the
    directory cannot resolve (unknown, or the lookup failed) adds nobody; the lookup
    degrades to an empty list by design and the people named directly still get theirs.
    """
    people: dict[str, None] = dict.fromkeys(body.recipient_user_ids)
    for team_id in dict.fromkeys(body.recipient_team_ids):
        members = list_team_member_ids(tenant_id, team_id, source_service=_SOURCE_SERVICE)
        if not members:
            logger.warning("Team has no resolvable members", extra={"team_id": team_id})
        people.update(dict.fromkeys(members))
    return list(people)


@app.post("/notifications/send")
@tracer.capture_method
def send_notification():
    """Send a notification to active members of the caller's tenant: people and teams.

    One contract for every caller (user, service, API key):

    - the caller holds ``notifications:send`` (tenant administrators, via
      ``*:*``; no other system role);
    - the tenant is the caller's own, from the token, never from the body;
    - ``recipientTeamIds`` are expanded to their members and, with ``recipientUserIds``,
      de-duplicated: a person in two teams and in the user list gets one notification;
    - more distinct people than ``maxRecipients`` (200 when absent) is a 422
      ``RECIPIENT_LIMIT_EXCEEDED`` and nothing is sent;
    - the answer holds one outcome per person: ``delivered``, ``filtered`` (the person
      turned this type off) or ``not_found``. ``not_found`` is the same answer for "no such
      user" and "not in your tenant", so the route cannot be used to probe other tenants'
      user ids;
    - ``actionUrl`` must be an in-app path (validated on the request model).
    """
    ctx = get_current_context()
    if not ctx.has_permission(SEND_PERMISSION):
        raise ForbiddenError(f"Missing required permission: {SEND_PERMISSION}")
    if not ctx.tenant_id:
        raise ForbiddenError("notifications/send requires a tenant context")

    body = parse_request_body(app, SendNotificationRequest)

    people = _recipients(body, ctx.tenant_id)
    limit = body.max_recipients or DEFAULT_MAX_RECIPIENTS
    if len(people) > limit:
        raise MediaLakeError(
            f"{len(people)} recipients is over the limit of {limit}; nothing was sent",
            error_code="RECIPIENT_LIMIT_EXCEEDED",
            status_code=422,
            details={"recipients": len(people), "maxRecipients": limit},
        )

    logger.info(
        "Sending notification via API",
        extra={"recipients": len(people), "type": body.notification_type},
    )
    # One batched read for everyone, not one GetItem per person.
    memberships = _memberships().get_many(people, ctx.tenant_id)

    occurred_at = body.occurred_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")
    results: list[dict[str, str]] = []
    for user_id in people:
        if not is_active(memberships.get(user_id)):
            results.append({"user_id": user_id, "outcome": "not_found"})
            continue
        request = NotificationRequest(
            tenant_id=ctx.tenant_id,
            recipient_user_id=user_id,
            notification_type=body.notification_type,
            # The caller's key is the source identity: same key + recipient + type
            # → same notification id → the second send is a no-op (ML-009).
            source_event_id=body.idempotency_key,
            source_event_time=occurred_at,
            title=body.title,
            body=body.body,
            priority=body.priority,
            action_url=body.action_url,
            metadata=body.metadata,
            group_key=body.group_key,
        )
        # Same in-process path the bridges use: preferences → idempotent persist →
        # realtime push. A repeat of an applied send is still "delivered": the person has it.
        outcome = deliver(request, metrics=metrics)
        results.append(
            {
                "user_id": user_id,
                "outcome": "filtered" if outcome is DeliveryOutcome.FILTERED else "delivered",
            }
        )

    metrics.add_metric(name="SendNotification", unit=MetricUnit.Count, value=len(results))
    # ``json_response()`` converts snake_case dict keys to camelCase at the API boundary.
    return json_response({"results": results})
