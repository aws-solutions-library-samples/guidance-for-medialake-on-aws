"""S3 Event Processor example.

This example demonstrates:
- Processing S3 events (object created/deleted)
- Extracting object metadata
- Processing different file types
- Error handling for S3 operations
- Metrics for file processing
"""

import os
from typing import Any
from urllib.parse import unquote_plus

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.data_classes import S3Event, event_source
from aws_lambda_powertools.utilities.typing import LambdaContext

# Initialize Powertools
logger = Logger()
tracer = Tracer()
metrics = Metrics()

# AWS clients
s3_client = boto3.client("s3")

# Environment variables
OUTPUT_BUCKET = os.environ.get("OUTPUT_BUCKET", "")
TABLE_NAME = os.environ.get("TABLE_NAME", "")


@tracer.capture_method
def process_image(bucket: str, key: str, size: int) -> dict[str, Any]:
    """Process an image file.

    Args:
        bucket: S3 bucket name
        key: S3 object key
        size: File size in bytes

    Returns:
        Processing result with metadata
    """
    logger.info("Processing image", extra={"bucket": bucket, "key": key, "size": size})

    # Get object metadata
    response = s3_client.head_object(Bucket=bucket, Key=key)
    content_type = response.get("ContentType", "unknown")

    # Simulate image processing (thumbnail generation, metadata extraction)
    # In a real implementation:
    # - Download image
    # - Generate thumbnails
    # - Extract EXIF data
    # - Store results

    tracer.put_annotation("content_type", content_type)
    metrics.add_metric(name="ImagesProcessed", unit=MetricUnit.Count, value=1)
    metrics.add_metric(name="ImageBytes", unit=MetricUnit.Bytes, value=size)

    return {
        "status": "processed",
        "type": "image",
        "content_type": content_type,
        "size": size,
    }


@tracer.capture_method
def process_video(bucket: str, key: str, size: int) -> dict[str, Any]:
    """Process a video file.

    Args:
        bucket: S3 bucket name
        key: S3 object key
        size: File size in bytes

    Returns:
        Processing result
    """
    logger.info("Processing video", extra={"bucket": bucket, "key": key, "size": size})

    # Videos typically require more resources
    # Consider triggering a separate Lambda with HEAVY profile
    # or using Step Functions for orchestration

    tracer.put_annotation("file_type", "video")
    metrics.add_metric(name="VideosProcessed", unit=MetricUnit.Count, value=1)
    metrics.add_metric(name="VideoBytes", unit=MetricUnit.Bytes, value=size)

    return {
        "status": "queued",
        "type": "video",
        "size": size,
        "message": "Video processing queued for heavy compute",
    }


@tracer.capture_method
def process_document(bucket: str, key: str, size: int) -> dict[str, Any]:
    """Process a document file.

    Args:
        bucket: S3 bucket name
        key: S3 object key
        size: File size in bytes

    Returns:
        Processing result
    """
    logger.info("Processing document", extra={"bucket": bucket, "key": key, "size": size})

    # Simulate document processing (text extraction, indexing)
    tracer.put_annotation("file_type", "document")
    metrics.add_metric(name="DocumentsProcessed", unit=MetricUnit.Count, value=1)

    return {
        "status": "processed",
        "type": "document",
        "size": size,
    }


@tracer.capture_method
def handle_s3_record(record: dict[str, Any]) -> dict[str, Any]:
    """Handle a single S3 event record.

    Args:
        record: S3 event record

    Returns:
        Processing result
    """
    # Extract event details
    event_name = record["eventName"]
    bucket = record["s3"]["bucket"]["name"]
    key = unquote_plus(record["s3"]["object"]["key"])
    size = record["s3"]["object"].get("size", 0)

    # Add context to logs
    logger.append_keys(
        bucket=bucket,
        key=key,
        event_name=event_name,
    )

    # Add X-Ray annotations
    tracer.put_annotation("bucket", bucket)
    tracer.put_annotation("event_name", event_name)

    logger.info("Handling S3 event", extra={"size": size})

    # Handle different event types
    if event_name.startswith("ObjectCreated"):
        return handle_object_created(bucket, key, size)
    elif event_name.startswith("ObjectRemoved"):
        return handle_object_removed(bucket, key)
    else:
        logger.warning("Unhandled event type", extra={"event_name": event_name})
        return {"status": "ignored", "event_name": event_name}


@tracer.capture_method
def handle_object_created(bucket: str, key: str, size: int) -> dict[str, Any]:
    """Handle object created event.

    Args:
        bucket: S3 bucket name
        key: S3 object key
        size: File size in bytes

    Returns:
        Processing result
    """
    # Determine file type from extension
    key_lower = key.lower()

    if key_lower.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
        return process_image(bucket, key, size)
    elif key_lower.endswith((".mp4", ".mov", ".avi", ".mkv", ".webm")):
        return process_video(bucket, key, size)
    elif key_lower.endswith((".pdf", ".doc", ".docx", ".txt")):
        return process_document(bucket, key, size)
    else:
        logger.info("Unsupported file type, skipping")
        metrics.add_metric(name="UnsupportedFiles", unit=MetricUnit.Count, value=1)
        return {"status": "skipped", "reason": "unsupported_file_type"}


@tracer.capture_method
def handle_object_removed(bucket: str, key: str) -> dict[str, Any]:
    """Handle object removed event.

    Args:
        bucket: S3 bucket name
        key: S3 object key

    Returns:
        Cleanup result
    """
    logger.info("Handling object removal")

    # Clean up derived assets (thumbnails, transcodes, etc.)
    # In a real implementation:
    # - Delete associated thumbnails
    # - Remove from search index
    # - Update database records

    metrics.add_metric(name="ObjectsRemoved", unit=MetricUnit.Count, value=1)

    return {"status": "cleaned", "bucket": bucket, "key": key}


@event_source(data_class=S3Event)
@logger.inject_lambda_context(log_event=True)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: S3Event, context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Main Lambda handler for S3 events.

    Args:
        event: S3 event
        context: Lambda context

    Returns:
        Processing results for all records
    """
    results = []
    errors = []

    for record in event.records:
        try:
            result = handle_s3_record(record.raw_event)
            results.append(result)
        except Exception as e:
            logger.exception(
                "Failed to process S3 record",
                extra={
                    "bucket": record.s3.bucket.name,
                    "key": record.s3.get_object.key,
                },
            )
            errors.append(
                {
                    "bucket": record.s3.bucket.name,
                    "key": record.s3.get_object.key,
                    "error": str(e),
                }
            )
            metrics.add_metric(name="ProcessingErrors", unit=MetricUnit.Count, value=1)

    # Log summary
    logger.info(
        "S3 event processing complete",
        extra={
            "total_records": len(event.records),
            "successful": len(results),
            "failed": len(errors),
        },
    )

    return {
        "processed": len(results),
        "failed": len(errors),
        "results": results,
        "errors": errors,
    }
