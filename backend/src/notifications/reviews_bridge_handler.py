"""Review → Notification bridge.

Translates ``media-lake.reviews`` lifecycle events into
``NotificationRequested`` events that the existing router Lambda
already knows how to deliver (same pattern as the pipeline bridge).

Routing rules (Review Service PRD):

* ``ReviewAssigned``       → each assignee ("you have a review").
* ``ReviewQueued``         → each user member of the queue ("a review is waiting").
* ``ReviewDecisionSubmitted`` → the requester (approve / reject /
  partially_approved outcomes). ``request_changes`` is intentionally
  skipped here — ``ReviewChangesRequested`` is the dedicated channel,
  so the requester is never double-notified.
* ``ReviewChangesRequested`` → the requester (with the reviewer's notes).
* ``ReviewSlaBreached``    → the requester (overdue / nobody to pick it up).
* ``ReviewResubmitted``    → each direct assignee (review is back).
* ``CommentCreated``       → each @mentioned user.

Recipients are bare user IDs only: service principals
(``service:workflow:…``, ``service:agent:…``) have no inbox and are
skipped. Queue members that are teams are not expanded (the event carries the
queue's user members only); a team member sees the review in the queue.

The bridge is best-effort: a failure to fan out one recipient never
prevents the others from receiving theirs.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict

from bridge_common import (
    BridgePublishError,
    SourceEvent,
    publish_notification_request,
    require_bus_name,
    run_batch,
)
from models import NotificationPriority, NotificationType

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Frontend route of the review workspace (`routes/_layout/review/$reviewId.tsx`).
UI_BASE_PATH = "/review"

_events_client: Any = None


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_human(user_id: str | None) -> bool:
    """Service principals (``service:…``) have no notification inbox."""
    return bool(user_id) and not str(user_id).startswith("service:")


# Upper bound on distinct recipients a single comment's mentions may notify,
# mirroring the asset-path cap (MAX_MENTIONS_PER_COMMENT) so one comment cannot
# enqueue an unbounded fan-out of notification requests.
MAX_MENTION_RECIPIENTS = 50


def _label(detail: dict[str, Any]) -> str:
    return detail.get("title") or detail.get("review_id") or "Review"


def _action_url(detail: dict[str, Any]) -> str | None:
    review_id = detail.get("review_id")
    return f"{UI_BASE_PATH}/{review_id}" if review_id else None


# ---------------------------------------------------------------------------
# Per-detail-type routing
# ---------------------------------------------------------------------------

# (type, priority, title, body) per recipient
_Plan = list[tuple[str, NotificationType, NotificationPriority, str, str]]


def _plan_for(detail_type: str, detail: dict[str, Any]) -> _Plan:
    label = _label(detail)
    plan: _Plan = []

    if detail_type == "ReviewAssigned":
        for assignee in detail.get("assignees") or []:
            if _is_human(assignee):
                plan.append(
                    (
                        assignee,
                        NotificationType.APPROVAL_REQUESTED,
                        NotificationPriority.NORMAL,
                        "Review assigned to you",
                        f"You have been assigned the review {label!r}.",
                    )
                )
        return plan

    if detail_type == "ReviewQueued":
        for member in detail.get("notify_user_ids") or []:
            if _is_human(member):
                plan.append(
                    (
                        member,
                        NotificationType.APPROVAL_REQUESTED,
                        NotificationPriority.NORMAL,
                        "Review waiting in your queue",
                        f"The review {label!r} is waiting to be picked up.",
                    )
                )
        return plan

    if detail_type == "ReviewDecisionSubmitted":
        decision = (detail.get("decision") or "").lower()
        requester = detail.get("requested_by")
        if not _is_human(requester):
            return plan
        if decision == "approve" or detail.get("status") == "partially_approved":
            outcome = (
                "partially approved" if detail.get("status") == "partially_approved" else "approved"
            )
            plan.append(
                (
                    requester,
                    NotificationType.APPROVAL_GRANTED,
                    NotificationPriority.NORMAL,
                    f"Review {outcome}",
                    f"Your review {label!r} was {outcome}.",
                )
            )
        elif decision == "reject":
            plan.append(
                (
                    requester,
                    NotificationType.APPROVAL_REJECTED,
                    NotificationPriority.HIGH,
                    "Review rejected",
                    f"Your review {label!r} was rejected.",
                )
            )
        # request_changes → handled by ReviewChangesRequested (no double-notify).
        return plan

    if detail_type == "ReviewChangesRequested":
        requester = detail.get("requested_by")
        if _is_human(requester):
            notes = detail.get("notes") or ""
            body = f"Changes were requested on your review {label!r}."
            if notes:
                body = f"{body} Notes: {notes}"
            plan.append(
                (
                    requester,
                    NotificationType.APPROVAL_REJECTED,
                    NotificationPriority.HIGH,
                    "Changes requested",
                    body,
                )
            )
        return plan

    if detail_type == "ReviewSlaBreached":
        requester = detail.get("requested_by")
        if _is_human(requester):
            if detail.get("needs_staffing"):
                title, body = (
                    "Review has nobody to pick it up",
                    f"Your review {label!r} is overdue and its queue has no members. "
                    "Ask an admin to add reviewers to the queue, or move the review.",
                )
            else:
                title, body = (
                    "Review overdue",
                    f"Your review {label!r} passed its due date.",
                )
            plan.append(
                (
                    requester,
                    NotificationType.SYSTEM_ANNOUNCEMENT,
                    NotificationPriority.HIGH,
                    title,
                    body,
                )
            )
        return plan

    if detail_type == "ReviewResubmitted":
        for assignee in detail.get("assignees") or []:
            if _is_human(assignee):
                plan.append(
                    (
                        assignee,
                        NotificationType.APPROVAL_REQUESTED,
                        NotificationPriority.NORMAL,
                        "Review resubmitted",
                        f"The review {label!r} was resubmitted and is back in your queue.",
                    )
                )
        return plan

    if detail_type == "CommentCreated":
        # Dedupe (one comment that @-mentions the same person twice must not
        # fan out two notifications) while preserving first-seen order, and cap
        # the fan-out so a single comment cannot enqueue an unbounded number of
        # notification requests. Author-exclusion is NOT possible here: the
        # CommentCreated event carries no author field (see reviews/domain/
        # events.py) — excluding the commenter needs the producer to emit it.
        seen: set[str] = set()
        emitted = 0
        for mentioned in detail.get("mentions") or []:
            if not _is_human(mentioned) or mentioned in seen:
                continue
            seen.add(mentioned)
            if emitted >= MAX_MENTION_RECIPIENTS:
                logger.warning(
                    "CommentCreated mentions exceeded cap; truncating fan-out",
                    extra={"cap": MAX_MENTION_RECIPIENTS},
                )
                break
            emitted += 1
            plan.append(
                (
                    mentioned,
                    NotificationType.COMMENT_MENTION,
                    NotificationPriority.NORMAL,
                    "You were mentioned",
                    "You were mentioned in a review comment.",
                )
            )
        return plan

    logger.warning("Unhandled review event detail-type", extra={"detail_type": detail_type})
    return plan


# ---------------------------------------------------------------------------
# EventBridge publish
# ---------------------------------------------------------------------------


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    detail_type = source.detail_type
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    if not tenant_id:
        logger.warning(
            "Review event missing tenant_id; skipping", extra={"detail_type": detail_type}
        )
        return 0

    plan = _plan_for(detail_type, detail)
    if not plan:
        return 0

    metadata = {
        "review_id": detail.get("review_id") or "",
        "detail_type": detail_type,
    }
    action_url = _action_url(detail)
    correlation_id = detail.get("correlation_id")

    published = 0
    failed = 0
    for recipient, ntype, priority, title, body in plan:
        if publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=recipient,
            notification_type=ntype,
            priority=priority,
            title=title,
            body=body,
            action_url=action_url,
            metadata=metadata,
            correlation_id=correlation_id,
            metrics=metrics,
        ):
            published += 1
        else:
            failed += 1

    if failed:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=failed)
        raise BridgePublishError(f"{failed} NotificationRequested publishes were not accepted")

    metrics.add_metric(name="ReviewEventsBridged", unit=MetricUnit.Count, value=1)
    logger.info(
        "Review event bridged",
        extra={
            "detail_type": detail_type,
            "tenant_id": tenant_id,
            "review_id": detail.get("review_id"),
            "recipients": len(plan),
            "published": published,
        },
    )
    return published


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge review lifecycle events to ``NotificationRequested`` events."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
