"""DynamoDB Streams handler example.

This example demonstrates:
- DynamoDB Streams event handling
- Change Data Capture (CDC) processing
- INSERT/MODIFY/REMOVE event routing
- Maintaining materialized views
- Sending notifications on changes
"""

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.dynamo_db_stream_event import (
    DynamoDBRecord,
    DynamoDBRecordEventName,
)
from aws_lambda_powertools.utilities.typing import LambdaContext

# Initialize Powertools
logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Batch processor for DynamoDB Streams
processor = BatchProcessor(event_type=EventType.DYNAMO_DB_STREAM)

# Environment variables
SEARCH_INDEX_TABLE = os.environ.get("SEARCH_INDEX_TABLE", "")
NOTIFICATION_TOPIC = os.environ.get("NOTIFICATION_TOPIC", "")


def deserialize_dynamodb_item(item: dict[str, Any] | None) -> dict[str, Any] | None:
    """Deserialize DynamoDB item to plain Python dict.

    Args:
        item: DynamoDB formatted item

    Returns:
        Deserialized item or None
    """
    if item is None:
        return None

    # Simple deserializer - in production, use boto3.dynamodb.types.TypeDeserializer
    result = {}
    for key, value in item.items():
        if "S" in value:
            result[key] = value["S"]
        elif "N" in value:
            result[key] = float(value["N"])
        elif "BOOL" in value:
            result[key] = value["BOOL"]
        elif "M" in value:
            result[key] = deserialize_dynamodb_item(value["M"])
        elif "L" in value:
            result[key] = [deserialize_dynamodb_item({"item": v})["item"] for v in value["L"]]
        elif "NULL" in value:
            result[key] = None
    return result


@tracer.capture_method
def handle_insert(record: DynamoDBRecord) -> dict[str, Any]:
    """Handle INSERT event - new item added.

    Args:
        record: DynamoDB stream record

    Returns:
        Processing result
    """
    new_image = deserialize_dynamodb_item(record.dynamodb.new_image)

    logger.info("Processing INSERT", extra={"new_image": new_image})

    # Index in search
    index_item(new_image)

    # Send notification for new items
    send_notification("item_created", new_image)

    metrics.add_metric(name="ItemsInserted", unit=MetricUnit.Count, value=1)

    return {"action": "insert", "status": "completed"}


@tracer.capture_method
def handle_modify(record: DynamoDBRecord) -> dict[str, Any]:
    """Handle MODIFY event - item updated.

    Args:
        record: DynamoDB stream record

    Returns:
        Processing result
    """
    old_image = deserialize_dynamodb_item(record.dynamodb.old_image)
    new_image = deserialize_dynamodb_item(record.dynamodb.new_image)

    logger.info(
        "Processing MODIFY",
        extra={"old_image": old_image, "new_image": new_image},
    )

    # Detect what changed
    changes = detect_changes(old_image, new_image)

    if changes:
        # Update search index
        update_index(new_image)

        # Send notification if significant change
        if is_significant_change(changes):
            send_notification("item_updated", new_image, changes=changes)

    metrics.add_metric(name="ItemsModified", unit=MetricUnit.Count, value=1)

    return {"action": "modify", "status": "completed", "changes": list(changes.keys())}


@tracer.capture_method
def handle_remove(record: DynamoDBRecord) -> dict[str, Any]:
    """Handle REMOVE event - item deleted.

    Args:
        record: DynamoDB stream record

    Returns:
        Processing result
    """
    old_image = deserialize_dynamodb_item(record.dynamodb.old_image)

    logger.info("Processing REMOVE", extra={"old_image": old_image})

    # Remove from search index
    remove_from_index(old_image)

    # Send deletion notification
    send_notification("item_deleted", old_image)

    metrics.add_metric(name="ItemsRemoved", unit=MetricUnit.Count, value=1)

    return {"action": "remove", "status": "completed"}


@tracer.capture_method
def index_item(item: dict[str, Any] | None) -> None:
    """Index item in search index.

    Args:
        item: Item to index
    """
    if not item:
        return

    logger.debug("Indexing item", extra={"item_id": item.get("pk")})
    # In production: Write to OpenSearch, Elasticsearch, etc.


@tracer.capture_method
def update_index(item: dict[str, Any] | None) -> None:
    """Update item in search index.

    Args:
        item: Item to update
    """
    if not item:
        return

    logger.debug("Updating index", extra={"item_id": item.get("pk")})
    # In production: Update OpenSearch document


@tracer.capture_method
def remove_from_index(item: dict[str, Any] | None) -> None:
    """Remove item from search index.

    Args:
        item: Item to remove
    """
    if not item:
        return

    logger.debug("Removing from index", extra={"item_id": item.get("pk")})
    # In production: Delete from OpenSearch


@tracer.capture_method
def detect_changes(
    old_item: dict[str, Any] | None, new_item: dict[str, Any] | None
) -> dict[str, Any]:
    """Detect changes between old and new item.

    Args:
        old_item: Previous item state
        new_item: New item state

    Returns:
        Dictionary of changed fields with old and new values
    """
    if not old_item or not new_item:
        return {}

    changes = {}
    all_keys = set(old_item.keys()) | set(new_item.keys())

    for key in all_keys:
        old_value = old_item.get(key)
        new_value = new_item.get(key)

        if old_value != new_value:
            changes[key] = {"old": old_value, "new": new_value}

    return changes


def is_significant_change(changes: dict[str, Any]) -> bool:
    """Determine if changes are significant enough for notification.

    Args:
        changes: Dictionary of changes

    Returns:
        True if changes are significant
    """
    # Define which fields trigger notifications
    significant_fields = {"status", "title", "owner", "assignee"}
    return bool(set(changes.keys()) & significant_fields)


@tracer.capture_method
def send_notification(
    event_type: str,
    item: dict[str, Any] | None,
    changes: dict[str, Any] | None = None,
) -> None:
    """Send notification about item change.

    Args:
        event_type: Type of change event
        item: The item that changed
        changes: Optional dictionary of changes
    """
    if not item:
        return

    logger.info(
        "Sending notification",
        extra={
            "event_type": event_type,
            "item_id": item.get("pk"),
            "changes": changes,
        },
    )

    # In production: Publish to SNS/EventBridge
    metrics.add_metric(name="NotificationsSent", unit=MetricUnit.Count, value=1)


def record_handler(record: DynamoDBRecord) -> dict[str, Any]:
    """Handle a single DynamoDB stream record.

    Args:
        record: DynamoDB stream record

    Returns:
        Processing result
    """
    event_name = record.event_name

    # Add context to logs
    logger.append_keys(
        event_name=event_name.value if event_name else "unknown",
        sequence_number=record.dynamodb.sequence_number,
    )

    tracer.put_annotation("event_name", event_name.value if event_name else "unknown")

    # Route based on event type
    if event_name == DynamoDBRecordEventName.INSERT:
        return handle_insert(record)
    elif event_name == DynamoDBRecordEventName.MODIFY:
        return handle_modify(record)
    elif event_name == DynamoDBRecordEventName.REMOVE:
        return handle_remove(record)
    else:
        logger.warning("Unknown event name", extra={"event_name": event_name})
        return {"action": "unknown", "status": "ignored"}


@logger.inject_lambda_context(log_event=True)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Main Lambda handler for DynamoDB Streams.

    Uses batch processing with partial failure reporting.

    Args:
        event: DynamoDB Streams event
        context: Lambda context

    Returns:
        Partial batch failure response
    """
    batch_size = len(event.get("Records", []))
    logger.info("Processing DynamoDB stream batch", extra={"batch_size": batch_size})

    metrics.add_metric(name="StreamBatchSize", unit=MetricUnit.Count, value=batch_size)

    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
