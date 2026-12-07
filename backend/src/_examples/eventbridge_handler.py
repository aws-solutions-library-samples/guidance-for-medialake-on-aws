"""EventBridge/Scheduled event handler example.

This example demonstrates:
- EventBridge event handling
- Scheduled (cron) job processing
- Different event types routing
- Idempotent execution for scheduled jobs
- Metrics for scheduled operations
"""

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.data_classes import EventBridgeEvent, event_source
from aws_lambda_powertools.utilities.typing import LambdaContext

# Initialize Powertools
logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Environment variables
TABLE_NAME = os.environ.get("TABLE_NAME", "")
# Naming inputs must never carry hardcoded fallbacks — a missing value fails
# fast at cold start instead of flowing into resource names. In real handlers
# use shared_utilities.config_utils.get_env("ENVIRONMENT", required=True).
ENVIRONMENT = os.environ["ENVIRONMENT"]


@tracer.capture_method
def handle_scheduled_cleanup() -> dict[str, Any]:
    """Handle scheduled cleanup job.

    Runs on a schedule to clean up expired data.

    Returns:
        Cleanup results
    """
    logger.info("Running scheduled cleanup")

    # Simulate cleanup operations
    # In a real implementation:
    # - Query for expired items
    # - Delete or archive them
    # - Update indexes

    cleaned_count = 42  # Simulated

    metrics.add_metric(name="ItemsCleaned", unit=MetricUnit.Count, value=cleaned_count)
    metrics.add_dimension(name="JobType", value="cleanup")

    return {
        "status": "completed",
        "items_cleaned": cleaned_count,
        "timestamp": datetime.now(UTC).isoformat(),
    }


@tracer.capture_method
def handle_scheduled_report() -> dict[str, Any]:
    """Handle scheduled report generation.

    Runs on a schedule to generate reports.

    Returns:
        Report generation results
    """
    logger.info("Generating scheduled report")

    # Simulate report generation
    # In a real implementation:
    # - Aggregate data
    # - Generate report
    # - Store in S3 or send via email

    metrics.add_metric(name="ReportsGenerated", unit=MetricUnit.Count, value=1)
    metrics.add_dimension(name="JobType", value="report")

    return {
        "status": "completed",
        "report_id": "report-123",
        "timestamp": datetime.now(UTC).isoformat(),
    }


@tracer.capture_method
def handle_media_event(detail: dict[str, Any]) -> dict[str, Any]:
    """Handle media-related EventBridge events.

    Args:
        detail: Event detail from EventBridge

    Returns:
        Processing result
    """
    event_type = detail.get("event_type", "unknown")
    media_id = detail.get("media_id", "unknown")

    logger.info(
        "Processing media event",
        extra={"event_type": event_type, "media_id": media_id},
    )

    tracer.put_annotation("event_type", event_type)
    tracer.put_annotation("media_id", media_id)

    # Route based on event type
    if event_type == "media.uploaded":
        return handle_media_uploaded(detail)
    elif event_type == "media.processed":
        return handle_media_processed(detail)
    elif event_type == "media.deleted":
        return handle_media_deleted(detail)
    else:
        logger.warning("Unknown media event type", extra={"event_type": event_type})
        return {"status": "ignored", "reason": f"Unknown event type: {event_type}"}


@tracer.capture_method
def handle_media_uploaded(detail: dict[str, Any]) -> dict[str, Any]:
    """Handle media uploaded event."""
    media_id = detail.get("media_id")
    logger.info("Processing media upload", extra={"media_id": media_id})

    # Trigger processing pipeline
    metrics.add_metric(name="MediaUploaded", unit=MetricUnit.Count, value=1)

    return {"status": "processing_started", "media_id": media_id}


@tracer.capture_method
def handle_media_processed(detail: dict[str, Any]) -> dict[str, Any]:
    """Handle media processed event."""
    media_id = detail.get("media_id")
    logger.info("Media processing completed", extra={"media_id": media_id})

    # Update status, notify user, etc.
    metrics.add_metric(name="MediaProcessed", unit=MetricUnit.Count, value=1)

    return {"status": "completed", "media_id": media_id}


@tracer.capture_method
def handle_media_deleted(detail: dict[str, Any]) -> dict[str, Any]:
    """Handle media deleted event."""
    media_id = detail.get("media_id")
    logger.info("Processing media deletion", extra={"media_id": media_id})

    # Clean up related resources
    metrics.add_metric(name="MediaDeleted", unit=MetricUnit.Count, value=1)

    return {"status": "cleaned", "media_id": media_id}


@event_source(data_class=EventBridgeEvent)
@logger.inject_lambda_context(log_event=True)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: EventBridgeEvent, context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Main Lambda handler for EventBridge events.

    Routes events based on source and detail-type.

    Args:
        event: EventBridge event
        context: Lambda context

    Returns:
        Processing result
    """
    source = event.source
    detail_type = event.detail_type
    detail = event.detail

    logger.append_keys(
        event_source=source,
        detail_type=detail_type,
    )

    tracer.put_annotation("source", source)
    tracer.put_annotation("detail_type", detail_type)

    logger.info("Processing EventBridge event")

    # Route based on event source and type
    if source == "aws.events" and detail_type == "Scheduled Event":
        # Scheduled event - determine job type from rule or detail
        job_type = detail.get("job_type", "cleanup")

        if job_type == "cleanup":
            result = handle_scheduled_cleanup()
        elif job_type == "report":
            result = handle_scheduled_report()
        else:
            result = {"status": "ignored", "reason": f"Unknown job type: {job_type}"}

    elif source == "media-lake.media":
        # Media service events
        result = handle_media_event(detail)

    else:
        logger.warning(
            "Unhandled event source",
            extra={"source": source, "detail_type": detail_type},
        )
        result = {"status": "ignored", "reason": f"Unhandled source: {source}"}

    logger.info("Event processing complete", extra={"result": result})
    return result
