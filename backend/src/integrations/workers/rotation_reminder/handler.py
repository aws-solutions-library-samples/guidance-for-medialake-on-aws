"""Rotation Reminder Worker — EventBridge scheduled Lambda.

Queries integrations with rotation enabled, evaluates reminderDaysBefore
schedule against nextRotationAt, and publishes RotationReminderDue events
to EventBridge for the Notifications Service to consume.

"""

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.events import publish_detail

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_table_name = os.environ["INTEGRATIONS_TABLE_NAME"]

_dynamodb = boto3.resource("dynamodb")
_table = _dynamodb.Table(_table_name)


def _publish_event(source: str, detail_type: str, detail: dict) -> None:
    """Publish a domain event through the shared publisher (fire-and-forget).

    ``publish_detail`` stamps the platform envelope (``event_id``, ``timestamp``,
    ``tenant_id``, ``correlation_id``) this worker used to omit and logs
    and counts a rejected entry; it never raises into the worker.
    """
    publish_detail(source, detail_type, detail, tenant_id=detail.get("tenantId"))


@tracer.capture_method
def _scan_rotation_enabled_integrations() -> list[dict[str, Any]]:
    """Scan GSI1 for all integrations with rotation enabled.

    Returns a list of integration items that have rotation_config.enabled = true
    and status = active.
    """
    integrations: list[dict[str, Any]] = []
    last_key = None

    while True:
        kwargs: dict[str, Any] = {
            "FilterExpression": ("#status = :active"),
            "ExpressionAttributeNames": {
                "#status": "status",
            },
            "ExpressionAttributeValues": {
                ":active": "active",
            },
            "IndexName": "GSI1",
        }
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key

        resp = _table.scan(**kwargs)
        items = resp.get("Items", [])

        for item in items:
            rotation_config = item.get("rotation_config")
            if (
                rotation_config
                and isinstance(rotation_config, dict)
                and rotation_config.get("enabled")
            ):
                integrations.append(item)

        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break

    return integrations


@tracer.capture_method
def _evaluate_reminders(integration: dict[str, Any], now: datetime) -> list[int]:
    """Evaluate which reminder thresholds are due for an integration.

    Compares the current date against nextRotationAt and the configured
    reminderDaysBefore values. Returns a list of days_until_rotation values
    that match a reminder threshold.

    Args:
        integration: The integration DynamoDB item.
        now: Current UTC datetime.

    Returns:
        List of matching reminder day values (e.g., [7, 3] if both are due).
    """
    rotation_config = integration.get("rotation_config", {})
    if not rotation_config:
        return []

    next_rotation_at = rotation_config.get("next_rotation_at")
    if not next_rotation_at:
        return []

    try:
        if isinstance(next_rotation_at, str):
            rotation_date = datetime.fromisoformat(next_rotation_at.replace("Z", "+00:00"))
        else:
            rotation_date = next_rotation_at
    except (ValueError, TypeError):
        logger.warning(
            "Invalid next_rotation_at format",
            extra={
                "integration_id": integration.get("integration_id", ""),
                "value": next_rotation_at,
            },
        )
        return []

    # Make both timezone-aware for comparison
    if rotation_date.tzinfo is None:
        rotation_date = rotation_date.replace(tzinfo=UTC)

    days_until = (rotation_date - now).days
    if days_until < 0:
        # Already past due — send the closest reminder
        return [0]

    reminder_days = rotation_config.get("reminder_days_before", [14, 7, 3, 1])

    # Find which reminder thresholds match today
    matching = []
    for threshold in reminder_days:
        if days_until <= threshold:
            matching.append(threshold)

    # Only return the most specific (smallest) matching threshold
    # to avoid sending duplicate reminders
    if matching:
        return [min(matching)]

    return []


@tracer.capture_method
def _process_reminders(now: datetime) -> dict[str, int]:
    """Scan all rotation-enabled integrations and publish reminders.

    Returns a summary dict with counts of reminders sent and skipped.
    """
    integrations = _scan_rotation_enabled_integrations()
    reminders_sent = 0
    skipped = 0

    for integration in integrations:
        tenant_id = integration.get("tenant_id", "")
        integration_id = integration.get("integration_id", "")
        integration_name = integration.get("name", "")
        rotation_config = integration.get("rotation_config", {})
        next_rotation_at = rotation_config.get("next_rotation_at") if rotation_config else None

        matching_days = _evaluate_reminders(integration, now)

        if not matching_days:
            skipped += 1
            continue

        for days_threshold in matching_days:
            _publish_event(
                source="media-lake.integrations",
                detail_type="RotationReminderDue",
                detail={
                    "tenantId": tenant_id,
                    "integrationId": integration_id,
                    "integrationName": integration_name,
                    "daysUntilRotation": days_threshold,
                    "nextRotationAt": str(next_rotation_at) if next_rotation_at else None,
                    "performedBy": "system:rotation-reminder-worker",
                    "occurredAt": now.isoformat(),
                },
            )

            logger.info(
                "Rotation reminder published",
                extra={
                    "tenant_id": tenant_id,
                    "integration_id": integration_id,
                    "days_until_rotation": days_threshold,
                },
            )
            reminders_sent += 1

    return {
        "reminders_sent": reminders_sent,
        "skipped": skipped,
        "total_scanned": len(integrations),
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Evaluate rotation schedules and publish reminder events.

    Triggered by EventBridge scheduled rule (e.g., daily at 00:00 UTC).
    """
    now = datetime.now(UTC)

    logger.info("Starting rotation reminder evaluation", extra={"timestamp": now.isoformat()})

    result = _process_reminders(now)

    metrics.add_metric(
        name="RotationRemindersSent", unit=MetricUnit.Count, value=result["reminders_sent"]
    )
    metrics.add_metric(
        name="RotationRemindersSkipped", unit=MetricUnit.Count, value=result["skipped"]
    )
    metrics.add_metric(
        name="IntegrationsScanned", unit=MetricUnit.Count, value=result["total_scanned"]
    )

    logger.info("Rotation reminder evaluation complete", extra=result)
    return result
