"""Step Functions Task handler example.

This example demonstrates:
- Handling Step Functions task invocations
- Returning structured output for state machine
- Error handling with proper Step Functions semantics
- Heartbeat sending for long-running tasks
- Parallel task execution patterns
"""

import os
import time
from enum import StrEnum
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

# Initialize Powertools
logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Environment variables
TABLE_NAME = os.environ.get("TABLE_NAME", "")
S3_BUCKET = os.environ.get("S3_BUCKET", "")


class TaskStatus(StrEnum):
    """Task status values for Step Functions."""

    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PENDING = "PENDING"


class TaskError(Exception):
    """Custom exception for task failures.

    Provides structured error information for Step Functions.
    """

    def __init__(self, error_type: str, message: str, cause: str | None = None):
        self.error_type = error_type
        self.message = message
        self.cause = cause
        super().__init__(message)


@tracer.capture_method
def validate_input(task_input: dict[str, Any]) -> dict[str, Any]:
    """Validate task input.

    Step Functions task: ValidateInput

    Args:
        task_input: Input from Step Functions state

    Returns:
        Validated input with additional context

    Raises:
        TaskError: If validation fails
    """
    logger.info("Validating input", extra={"input": task_input})

    # Check required fields
    required_fields = ["media_id", "operation"]
    missing = [f for f in required_fields if f not in task_input]

    if missing:
        raise TaskError(
            error_type="ValidationError",
            message=f"Missing required fields: {', '.join(missing)}",
            cause="Input validation failed",
        )

    # Validate operation
    valid_operations = ["transcode", "thumbnail", "analyze", "extract"]
    operation = task_input.get("operation")

    if operation not in valid_operations:
        raise TaskError(
            error_type="ValidationError",
            message=f"Invalid operation: {operation}",
            cause=f"Must be one of: {', '.join(valid_operations)}",
        )

    metrics.add_metric(name="InputValidated", unit=MetricUnit.Count, value=1)

    return {
        "status": TaskStatus.SUCCESS.value,
        "validated_input": task_input,
        "timestamp": time.time(),
    }


@tracer.capture_method
def process_media(task_input: dict[str, Any]) -> dict[str, Any]:
    """Process media file.

    Step Functions task: ProcessMedia

    This is the main processing step that performs the requested operation.

    Args:
        task_input: Input containing media_id and operation

    Returns:
        Processing result

    Raises:
        TaskError: If processing fails
    """
    media_id = task_input.get("media_id")
    operation = task_input.get("operation")

    logger.info(
        "Processing media",
        extra={"media_id": media_id, "operation": operation},
    )

    tracer.put_annotation("media_id", media_id)
    tracer.put_annotation("operation", operation)

    try:
        # Simulate processing based on operation
        if operation == "transcode":
            result = transcode_media(media_id, task_input.get("settings", {}))
        elif operation == "thumbnail":
            result = generate_thumbnail(media_id, task_input.get("settings", {}))
        elif operation == "analyze":
            result = analyze_media(media_id)
        elif operation == "extract":
            result = extract_metadata(media_id)
        else:
            raise TaskError(
                error_type="UnsupportedOperation",
                message=f"Operation not implemented: {operation}",
            )

        metrics.add_metric(name="MediaProcessed", unit=MetricUnit.Count, value=1)
        metrics.add_dimension(name="Operation", value=operation)

        return {
            "status": TaskStatus.SUCCESS.value,
            "media_id": media_id,
            "operation": operation,
            "result": result,
        }

    except TaskError:
        raise
    except Exception as e:
        logger.exception("Processing failed")
        metrics.add_metric(name="ProcessingFailed", unit=MetricUnit.Count, value=1)

        raise TaskError(
            error_type="ProcessingError",
            message=str(e),
            cause="Media processing failed",
        ) from e


@tracer.capture_method
def transcode_media(media_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Transcode media to different format.

    Args:
        media_id: Media identifier
        settings: Transcoding settings

    Returns:
        Transcoding result
    """
    logger.info("Transcoding media", extra={"media_id": media_id, "settings": settings})

    # Simulate transcoding
    output_format = settings.get("format", "mp4")
    quality = settings.get("quality", "high")

    return {
        "output_key": f"transcoded/{media_id}.{output_format}",
        "format": output_format,
        "quality": quality,
        "duration_seconds": 120,  # Simulated
    }


@tracer.capture_method
def generate_thumbnail(media_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Generate thumbnail for media.

    Args:
        media_id: Media identifier
        settings: Thumbnail settings

    Returns:
        Thumbnail generation result
    """
    logger.info("Generating thumbnail", extra={"media_id": media_id})

    width = settings.get("width", 320)
    height = settings.get("height", 180)

    return {
        "thumbnail_key": f"thumbnails/{media_id}_thumb.jpg",
        "width": width,
        "height": height,
    }


@tracer.capture_method
def analyze_media(media_id: str) -> dict[str, Any]:
    """Analyze media content.

    Args:
        media_id: Media identifier

    Returns:
        Analysis results
    """
    logger.info("Analyzing media", extra={"media_id": media_id})

    # Simulate AI analysis
    return {
        "labels": ["outdoor", "nature", "landscape"],
        "objects": [
            {"name": "tree", "confidence": 0.95},
            {"name": "sky", "confidence": 0.92},
        ],
        "moderation": {"safe": True},
    }


@tracer.capture_method
def extract_metadata(media_id: str) -> dict[str, Any]:
    """Extract metadata from media.

    Args:
        media_id: Media identifier

    Returns:
        Extracted metadata
    """
    logger.info("Extracting metadata", extra={"media_id": media_id})

    return {
        "duration": 120.5,
        "codec": "h264",
        "resolution": "1920x1080",
        "bitrate": 5000000,
        "framerate": 30,
    }


@tracer.capture_method
def finalize_task(task_input: dict[str, Any]) -> dict[str, Any]:
    """Finalize processing and update records.

    Step Functions task: Finalize

    Args:
        task_input: Combined results from previous steps

    Returns:
        Final status
    """
    media_id = task_input.get("media_id")
    results = task_input.get("results", [])

    logger.info(
        "Finalizing task",
        extra={"media_id": media_id, "result_count": len(results)},
    )

    # Aggregate results
    # In production: Update database, send notifications

    metrics.add_metric(name="TasksFinalized", unit=MetricUnit.Count, value=1)

    return {
        "status": TaskStatus.SUCCESS.value,
        "media_id": media_id,
        "completed_operations": len(results),
        "message": "Processing complete",
    }


@logger.inject_lambda_context(log_event=True)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Main Lambda handler for Step Functions tasks.

    Routes to appropriate task handler based on the 'task' field.

    Args:
        event: Step Functions task input
        context: Lambda context

    Returns:
        Task output for Step Functions

    Raises:
        TaskError: Structured error for Step Functions error handling
    """
    # Get task type from input
    task = event.get("task", "process")

    logger.append_keys(task=task)
    tracer.put_annotation("task", task)

    logger.info("Executing Step Functions task")

    try:
        # Route to appropriate handler
        if task == "validate":
            return validate_input(event.get("input", {}))
        elif task == "process":
            return process_media(event.get("input", {}))
        elif task == "finalize":
            return finalize_task(event.get("input", {}))
        else:
            raise TaskError(
                error_type="UnknownTask",
                message=f"Unknown task type: {task}",
                cause="Task routing failed",
            )

    except TaskError as e:
        # Return structured error for Step Functions
        logger.error(
            "Task failed",
            extra={
                "error_type": e.error_type,
                # `error_message`, not `message`: `message` is a reserved LogRecord
                # attribute and `logging` raises KeyError rather than dropping it.
                "error_message": e.message,
                "cause": e.cause,
            },
        )
        metrics.add_metric(name="TasksFailed", unit=MetricUnit.Count, value=1)

        # Re-raise to let Step Functions handle the error
        raise

    except Exception as e:
        logger.exception("Unexpected error")
        metrics.add_metric(name="UnexpectedErrors", unit=MetricUnit.Count, value=1)

        raise TaskError(
            error_type="InternalError",
            message="An unexpected error occurred",
            cause=str(e),
        ) from e
