"""Pipeline → Notification bridge.

This Lambda translates pipeline lifecycle events (``media-lake.pipelines``
source) into notifications, delivered in process through :mod:`delivery`.

Routing rules (per the product requirements):

* ``PipelineCreated``
  - If the pipeline was created by a *human* (``creator_principal_type
    == "user"``): notify the creator directly **and** every subscriber
    of ``pipeline.created``.
  - If the pipeline was created via *API key / service*: notify only
    subscribers of ``pipeline.created``. Service callers do not have a
    user inbox to receive a "you created a pipeline" notification.

* ``PipelineDeployed``
  - Always notify the creator (when human) and every subscriber of
    ``pipeline.deployed``.

* ``PipelineDeploymentFailed``
  - Always notify the creator (when human) and every subscriber of
    ``pipeline.failed``.
* ``TriggerRejected`` from an AUTOMATED start (a schedule, a connector, a
  platform event)
  - Notify the pipeline owner and every subscriber of ``pipeline.failed``.
    Nobody else learns the run never existed: there is no execution to show.
    Manual and API starts (``PipelineTriggerRequested``) and webhooks are
    skipped, because their caller already got an answer.

A transient delivery failure for any recipient fails the source record
so it is retried; recipients already delivered are no-ops on the retry.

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
from models import NotificationPriority, NotificationType, SubscriptionTopic
from utils.dynamodb import SubscriptionRepository

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Frontend route of the pipeline canvas (`routes/_layout/workflows/canvas.$pipelineId.tsx`).
UI_BASE_PATH = "/workflows/canvas"

# Lazy singletons
_subscription_repo: SubscriptionRepository | None = None
_events_client: Any = None


def _get_subscription_repo() -> SubscriptionRepository:
    global _subscription_repo
    if _subscription_repo is None:
        _subscription_repo = SubscriptionRepository()
    return _subscription_repo


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


# ---------------------------------------------------------------------------
# Templating
# ---------------------------------------------------------------------------


_PIPELINE_NAME_FALLBACK = "Pipeline"


def _label_for_pipeline(detail: dict[str, Any]) -> str:
    """Human-friendly label for the pipeline (name, falling back to id)."""
    return detail.get("pipeline_name") or detail.get("pipeline_id") or _PIPELINE_NAME_FALLBACK


def _build_template(
    *,
    detail_type: str,
    detail: dict[str, Any],
    is_creator: bool,
) -> tuple[NotificationType, NotificationPriority, str, str] | None:
    """Return (type, priority, title, body) for a (detail_type, role).

    Returns ``None`` when there's no notification to emit for the
    combination — e.g. ``PipelineCreated`` for subscribers who aren't
    the creator gets a slightly different title than the creator's
    direct DM.
    """
    label = _label_for_pipeline(detail)

    if detail_type == "PipelineCreated":
        if is_creator:
            return (
                NotificationType.JOB_STARTED,
                NotificationPriority.LOW,
                "Pipeline created",
                f"Your pipeline {label!r} was created.",
            )
        return (
            NotificationType.JOB_STARTED,
            NotificationPriority.LOW,
            "New pipeline created",
            f"A new pipeline {label!r} was created in your tenant.",
        )

    if detail_type == "PipelineDeployed":
        if is_creator:
            return (
                NotificationType.JOB_COMPLETED,
                NotificationPriority.NORMAL,
                "Pipeline deployed",
                f"Your pipeline {label!r} was deployed successfully.",
            )
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.NORMAL,
            "Pipeline deployed",
            f"Pipeline {label!r} was deployed successfully.",
        )

    if detail_type == "TriggerRejected":
        why = _REJECTION_TEXT.get(str(detail.get("reason") or ""), "it could not start")
        what = _trigger_label(str(detail.get("trigger_source") or ""))
        subject = f"Your pipeline {label!r}" if is_creator else f"Pipeline {label!r}"
        return (
            NotificationType.JOB_FAILED,
            NotificationPriority.HIGH,
            "Pipeline run did not start",
            f"{subject} was triggered by {what} but did not run: {why}.",
        )

    if detail_type == "PipelineDeploymentFailed":
        message = detail.get("error_message") or "see deployment_error for details"
        if is_creator:
            return (
                NotificationType.JOB_FAILED,
                NotificationPriority.HIGH,
                "Pipeline deployment failed",
                f"Your pipeline {label!r} failed to deploy: {message}",
            )
        return (
            NotificationType.JOB_FAILED,
            NotificationPriority.HIGH,
            "Pipeline deployment failed",
            f"Pipeline {label!r} failed to deploy: {message}",
        )

    return None


#: Plain-language reasons for the ``TriggerRejected`` codes the trigger worker emits.
_REJECTION_TEXT = {
    "envelope_invalid": "the trigger sent a request the pipeline does not accept",
    "segment_row_fanout_exceeded": "it would have started too many runs at once",
    "hop_limit_exceeded": "it was started by a chain of pipelines that is too deep",
    "throttle_exhausted": "it stayed throttled until the retries ran out",
    "state_group_unresolved": "its event did not carry the field the pipeline groups state by",
    "single_flight_expired": "an earlier run of the same group was still running when it gave up",
}

#: Trigger sources whose caller already knows the outcome, so no notification.
_INTERACTIVE_SOURCES = ("media-lake.pipelines/PipelineTriggerRequested", "media-lake.webhooks/")


def _trigger_label(trigger_source: str) -> str:
    if trigger_source.startswith(("aws.events/", "aws.scheduler/")):
        return "its schedule"
    if trigger_source.startswith("media-lake.connectors/"):
        return "a connector event"
    return "a platform event"


def _is_automated_rejection(detail: dict[str, Any]) -> bool:
    source = str(detail.get("trigger_source") or "")
    return not source.startswith(_INTERACTIVE_SOURCES)


def _topic_for(detail_type: str) -> SubscriptionTopic | None:
    return {
        "PipelineCreated": SubscriptionTopic.PIPELINE_CREATED,
        "PipelineDeployed": SubscriptionTopic.PIPELINE_DEPLOYED,
        "PipelineDeploymentFailed": SubscriptionTopic.PIPELINE_FAILED,
        "TriggerRejected": SubscriptionTopic.PIPELINE_FAILED,
    }.get(detail_type)


def _action_url(detail: dict[str, Any]) -> str | None:
    pipeline_id = detail.get("pipeline_id")
    if not pipeline_id:
        return None
    return f"{UI_BASE_PATH}/{pipeline_id}"


def _resolve_creator(detail: dict[str, Any], detail_type: str) -> str | None:
    """Return the human creator's user_id when the event qualifies.

    Only returns a value when:
      * the event carries an explicit ``creator_principal_type``
        of ``user`` (or no value, treated as ``user`` for legacy
        events), and
      * an actor user_id is present on the event.
    """
    principal_type = (detail.get("creator_principal_type") or "user").lower()
    if principal_type != "user":
        return None

    if detail_type == "PipelineCreated":
        return detail.get("created_by") or None
    if detail_type == "PipelineDeployed":
        return detail.get("deployed_by") or None
    if detail_type == "PipelineDeploymentFailed":
        return detail.get("failed_by") or None
    if detail_type == "TriggerRejected":
        return detail.get("owner_id") or None
    return None


# ---------------------------------------------------------------------------
# Per-record processing
# ---------------------------------------------------------------------------


def _process_record(
    *,
    source: SourceEvent,
    bus_name: str,
) -> dict[str, int]:
    """Fan out a single pipeline event to its recipients.

    Returns ``recipients`` and ``published`` counts. Raises when any delivery
    fails so the whole source record is retried (and eventually dead-lettered);
    the idempotent write makes re-delivering the others a no-op.
    """
    detail_type = source.detail_type
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    pipeline_id = detail.get("pipeline_id") or ""
    correlation_id = detail.get("correlation_id")

    if not tenant_id:
        logger.warning(
            "Pipeline event missing tenant_id; skipping",
            extra={"detail_type": detail_type, "pipeline_id": pipeline_id},
        )
        return {"recipients": 0, "published": 0}

    if detail_type == "TriggerRejected" and not _is_automated_rejection(detail):
        return {"recipients": 0, "published": 0}

    topic = _topic_for(detail_type)
    if topic is None:
        logger.warning(
            "Unhandled pipeline event detail-type",
            extra={"detail_type": detail_type},
        )
        return {"recipients": 0, "published": 0}

    # Build the recipient set: subscribers ∪ creator (when human).
    repo = _get_subscription_repo()
    subscriber_ids = set(repo.list_subscribers(tenant_id, topic))
    creator_id = _resolve_creator(detail, detail_type)

    recipients: list[tuple[str, bool]] = []  # (user_id, is_creator)
    seen: set[str] = set()
    if creator_id:
        recipients.append((creator_id, True))
        seen.add(creator_id)
    for sub_id in subscriber_ids:
        if sub_id in seen:
            continue
        seen.add(sub_id)
        recipients.append((sub_id, False))

    if not recipients:
        logger.info(
            "No recipients for pipeline event",
            extra={
                "detail_type": detail_type,
                "tenant_id": tenant_id,
                "pipeline_id": pipeline_id,
                "topic": topic.value,
            },
        )
        return {"recipients": 0, "published": 0}

    metadata = {
        "pipeline_id": pipeline_id,
        "pipeline_name": detail.get("pipeline_name") or "",
        "topic": topic.value,
    }
    if detail_type == "TriggerRejected":
        metadata.update(
            {
                "reason": detail.get("reason") or "",
                "trigger_source": detail.get("trigger_source") or "",
            }
        )
    if detail_type == "PipelineDeploymentFailed":
        metadata.update(
            {
                "error_code": detail.get("error_code") or "",
                "error_stage": detail.get("error_stage") or "",
            }
        )
    action_url = _action_url(detail)

    published = 0
    failed = 0
    for recipient_user_id, is_creator in recipients:
        template = _build_template(detail_type=detail_type, detail=detail, is_creator=is_creator)
        if template is None:
            continue
        notification_type, priority, title, body = template

        if publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=recipient_user_id,
            notification_type=notification_type,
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
        raise BridgePublishError(
            f"{failed} of {len(recipients)} NotificationRequested publishes were not accepted"
        )

    metrics.add_metric(name="PipelineEventsBridged", unit=MetricUnit.Count, value=1)
    metrics.add_metric(
        name="NotificationsPublishedFromBridge",
        unit=MetricUnit.Count,
        value=published,
    )

    logger.info(
        "Pipeline event bridged",
        extra={
            "detail_type": detail_type,
            "tenant_id": tenant_id,
            "pipeline_id": pipeline_id,
            "recipients": len(recipients),
            "published": published,
            "topic": topic.value,
        },
    )

    return {"recipients": len(recipients), "published": published}


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge pipeline lifecycle events to ``NotificationRequested`` events.

    Accepts both direct EventBridge invocations and SQS-batched envelopes.
    """
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
