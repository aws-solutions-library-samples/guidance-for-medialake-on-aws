"""SQS Batch Processor example with Pydantic validation.

This example demonstrates:
- Processing SQS messages with typed Pydantic models
- Partial batch failure reporting
- Multiple message type routing
- Validation error handling per message
"""

import json
import os
from enum import StrEnum
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from pydantic import BaseModel, Field, ValidationError, field_validator

# Initialize Powertools
logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Batch processor for SQS
processor = BatchProcessor(event_type=EventType.SQS)

# Environment variables
TABLE_NAME = os.environ.get("TABLE_NAME", "")


# =============================================================================
# Message Type Models with Pydantic
# =============================================================================


class MessageType(StrEnum):
    """Supported SQS message types."""

    PROCESS_MEDIA = "process_media"
    SEND_NOTIFICATION = "send_notification"
    UPDATE_INDEX = "update_index"
    CLEANUP = "cleanup"


class BaseMessage(BaseModel):
    """Base model for all SQS message bodies.

    All messages must include type and tenant_id.
    """

    type: MessageType = Field(..., description="Message type identifier")
    tenant_id: str = Field(..., min_length=1, description="Tenant identifier")
    correlation_id: str | None = Field(
        default=None, description="Request correlation ID for tracing"
    )

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant_id(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("tenant_id cannot be empty")
        return v.strip()


class ProcessMediaMessage(BaseMessage):
    """Message for media processing requests."""

    type: MessageType = MessageType.PROCESS_MEDIA
    media_id: str = Field(..., min_length=1, description="Media asset ID")
    operation: str = Field(
        ...,
        pattern="^(transcode|thumbnail|analyze|extract)$",
        description="Processing operation",
    )
    priority: int = Field(default=50, ge=0, le=100, description="Job priority")
    config: dict[str, Any] = Field(
        default_factory=dict, description="Operation-specific configuration"
    )

    @field_validator("media_id")
    @classmethod
    def validate_media_id(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("media_id cannot be empty")
        return v.strip()


class SendNotificationMessage(BaseMessage):
    """Message for sending notifications."""

    type: MessageType = MessageType.SEND_NOTIFICATION
    user_id: str = Field(..., min_length=1, description="User to notify")
    notification_type: str = Field(
        ...,
        pattern="^(info|success|warning|error)$",
        description="Notification severity",
    )
    title: str = Field(..., min_length=1, max_length=200, description="Notification title")
    body: str = Field(..., min_length=1, max_length=2000, description="Notification body")
    data: dict[str, Any] = Field(default_factory=dict, description="Additional notification data")
    channels: list[str] = Field(
        default=["in_app"],
        description="Notification channels (in_app, email, push)",
    )

    @field_validator("channels")
    @classmethod
    def validate_channels(cls, v: list[str]) -> list[str]:
        valid_channels = {"in_app", "email", "push", "sms"}
        for channel in v:
            if channel not in valid_channels:
                raise ValueError(f"Invalid channel: {channel}. Must be one of {valid_channels}")
        return v


class UpdateIndexMessage(BaseMessage):
    """Message for search index updates."""

    type: MessageType = MessageType.UPDATE_INDEX
    operation: str = Field(
        ...,
        pattern="^(index|update|delete)$",
        description="Index operation",
    )
    document_id: str = Field(..., min_length=1, description="Document ID")
    document: dict[str, Any] | None = Field(
        default=None, description="Document to index (for index/update)"
    )

    @field_validator("document")
    @classmethod
    def validate_document(cls, v: dict[str, Any] | None, info) -> dict[str, Any] | None:
        """Document is required for index/update operations."""
        operation = info.data.get("operation")
        if operation in ("index", "update") and v is None:
            raise ValueError("Document is required for index/update operations")
        return v


class CleanupMessage(BaseMessage):
    """Message for cleanup operations."""

    type: MessageType = MessageType.CLEANUP
    resource_type: str = Field(..., description="Type of resource to clean up")
    resource_ids: list[str] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="IDs of resources to clean up",
    )
    hard_delete: bool = Field(default=False, description="Hard delete vs soft delete (archive)")


# =============================================================================
# Message Parsing
# =============================================================================


def parse_message(body: str) -> BaseMessage:
    """Parse and validate SQS message body.

    Routes to appropriate model based on message type.

    Args:
        body: JSON string message body

    Returns:
        Validated message model

    Raises:
        ValidationError: If message is invalid
    """
    # Parse JSON
    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        raise ValidationError.from_exception_data(
            title="JSONDecodeError",
            line_errors=[
                {
                    "type": "json_invalid",
                    "loc": ("body",),
                    "msg": f"Invalid JSON: {str(e)}",
                    "input": body[:100],
                }
            ],
        ) from e

    # Get message type
    msg_type = data.get("type")
    if not msg_type:
        raise ValidationError.from_exception_data(
            title="ValidationError",
            line_errors=[
                {
                    "type": "missing",
                    "loc": ("type",),
                    "msg": "Field required",
                    "input": data,
                }
            ],
        )

    # Route to appropriate model
    model_map = {
        MessageType.PROCESS_MEDIA.value: ProcessMediaMessage,
        MessageType.SEND_NOTIFICATION.value: SendNotificationMessage,
        MessageType.UPDATE_INDEX.value: UpdateIndexMessage,
        MessageType.CLEANUP.value: CleanupMessage,
    }

    model_class = model_map.get(msg_type)
    if not model_class:
        raise ValidationError.from_exception_data(
            title="ValidationError",
            line_errors=[
                {
                    "type": "enum",
                    "loc": ("type",),
                    "msg": f"Invalid message type: {msg_type}",
                    "input": msg_type,
                }
            ],
        )

    return model_class.model_validate(data)


# =============================================================================
# Message Handlers
# =============================================================================


@tracer.capture_method
def handle_process_media(message: ProcessMediaMessage) -> dict[str, Any]:
    """Handle media processing request."""
    logger.info(
        "Processing media",
        extra={
            "media_id": message.media_id,
            "operation": message.operation,
            "priority": message.priority,
        },
    )

    tracer.put_annotation("media_id", message.media_id)
    tracer.put_annotation("operation", message.operation)

    # Simulate processing based on operation
    metrics.add_metric(name="MediaProcessed", unit=MetricUnit.Count, value=1)
    metrics.add_dimension(name="Operation", value=message.operation)

    return {
        "status": "completed",
        "media_id": message.media_id,
        "operation": message.operation,
    }


@tracer.capture_method
def handle_send_notification(message: SendNotificationMessage) -> dict[str, Any]:
    """Handle notification sending."""
    logger.info(
        "Sending notification",
        extra={
            "user_id": message.user_id,
            "notification_type": message.notification_type,
            "channels": message.channels,
        },
    )

    tracer.put_annotation("user_id", message.user_id)

    # Simulate sending notification
    metrics.add_metric(name="NotificationsSent", unit=MetricUnit.Count, value=1)
    metrics.add_dimension(name="Type", value=message.notification_type)

    return {
        "status": "sent",
        "user_id": message.user_id,
        "channels": message.channels,
    }


@tracer.capture_method
def handle_update_index(message: UpdateIndexMessage) -> dict[str, Any]:
    """Handle search index update."""
    logger.info(
        "Updating index",
        extra={
            "operation": message.operation,
            "document_id": message.document_id,
        },
    )

    tracer.put_annotation("index_operation", message.operation)

    # Simulate index update
    metrics.add_metric(name="IndexUpdates", unit=MetricUnit.Count, value=1)
    metrics.add_dimension(name="Operation", value=message.operation)

    return {
        "status": "completed",
        "operation": message.operation,
        "document_id": message.document_id,
    }


@tracer.capture_method
def handle_cleanup(message: CleanupMessage) -> dict[str, Any]:
    """Handle cleanup operation."""
    logger.info(
        "Running cleanup",
        extra={
            "resource_type": message.resource_type,
            "count": len(message.resource_ids),
            "hard_delete": message.hard_delete,
        },
    )

    # Simulate cleanup
    metrics.add_metric(
        name="ResourcesCleaned", unit=MetricUnit.Count, value=len(message.resource_ids)
    )

    return {
        "status": "completed",
        "resource_type": message.resource_type,
        "cleaned": len(message.resource_ids),
    }


# =============================================================================
# Record Handler for Batch Processor
# =============================================================================


def record_handler(record: SQSRecord) -> dict[str, Any]:
    """Handle a single SQS record.

    Parses, validates, and routes to appropriate handler.

    Args:
        record: SQS record

    Returns:
        Processing result

    Raises:
        Exception: If processing fails (triggers partial batch failure)
    """
    message_id = record.message_id

    # Add message context to all logs
    logger.append_keys(message_id=message_id)

    try:
        # Parse and validate message
        message = parse_message(record.body)

        # Add tenant context
        logger.append_keys(
            tenant_id=message.tenant_id,
            message_type=message.type.value,
        )

        if message.correlation_id:
            logger.append_keys(correlation_id=message.correlation_id)

        tracer.put_annotation("message_type", message.type.value)
        tracer.put_annotation("tenant_id", message.tenant_id)

        # Route to appropriate handler
        if isinstance(message, ProcessMediaMessage):
            result = handle_process_media(message)
        elif isinstance(message, SendNotificationMessage):
            result = handle_send_notification(message)
        elif isinstance(message, UpdateIndexMessage):
            result = handle_update_index(message)
        elif isinstance(message, CleanupMessage):
            result = handle_cleanup(message)
        else:
            # Should never happen due to parse_message validation
            raise ValueError(f"Unknown message type: {message.type}")

        logger.info("Message processed successfully", extra={"result": result})
        return result

    except ValidationError as e:
        # Log validation errors but don't retry (message is malformed)
        logger.warning(
            "Message validation failed",
            extra={
                "errors": e.errors(),
                "body": record.body[:500],  # Truncate for logging
            },
        )
        metrics.add_metric(name="ValidationErrors", unit=MetricUnit.Count, value=1)

        # Raise to trigger partial batch failure (message goes to DLQ)
        raise

    except Exception:
        logger.exception("Message processing failed")
        metrics.add_metric(name="ProcessingErrors", unit=MetricUnit.Count, value=1)
        raise


# =============================================================================
# Lambda Handler
# =============================================================================


@logger.inject_lambda_context(log_event=True)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Main Lambda handler for SQS batch events.

    Uses partial batch failure reporting to only retry failed messages.

    Args:
        event: SQS event with batch of records
        context: Lambda context

    Returns:
        Partial batch failure response with failed message IDs
    """
    batch_size = len(event.get("Records", []))
    logger.info("Processing batch", extra={"batch_size": batch_size})

    metrics.add_metric(name="BatchSize", unit=MetricUnit.Count, value=batch_size)

    # Process batch with partial failure handling
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
