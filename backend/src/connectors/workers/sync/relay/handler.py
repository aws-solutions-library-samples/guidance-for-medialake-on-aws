"""Sync Relay Lambda — rate-limited forwarder to connector ingestion queues.

Reads from the sync relay queue and forwards messages to the target
connector's ingestion queue, acting as a rate limiter.

"""

import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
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
from botocore.exceptions import ClientError
from infra import sync_job_state

logger = Logger()
tracer = Tracer()
metrics = Metrics()
processor = BatchProcessor(event_type=EventType.SQS)

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")

sqs = boto3.client("sqs")
dynamodb_resource = boto3.resource("dynamodb")


#: SQS answers a send to a deleted queue with this error code (the query protocol's
#: spelling, and the JSON protocol's ``QueueDoesNotExist``).
_QUEUE_GONE_CODES = frozenset({"AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist"})


def _get_queue_url_from_message(message_body: dict) -> str | None:
    """Extract target queue URL from relay message."""
    # The sync engine includes targetQueueUrl in the message
    return message_body.get("targetQueueUrl")


@tracer.capture_method
def record_handler(record: SQSRecord) -> dict[str, Any]:
    """Handle a single relay queue message — forward to connector queue."""
    body = json.loads(record.body)
    connector_id = body.get("connectorId", "")
    job_id = body.get("jobId", "")
    target_queue_url = body.get("targetQueueUrl", "")

    if not target_queue_url:
        logger.warning(
            "No target queue URL in relay message",
            extra={"connector_id": connector_id},
        )
        return {"status": "skipped", "reason": "no_target_queue"}

    if SYNC_JOB_TABLE and not sync_job_state.is_live(
        dynamodb_resource.Table(SYNC_JOB_TABLE), job_id
    ):
        # Cancelled, or erased with its connector: nothing to ingest for it any more.
        logger.info(
            "Dropping a relay message of a sync that is gone or cancelled",
            extra={"connector_id": connector_id, "job_id": job_id},
        )
        metrics.add_metric(name="RelayDropped", unit=MetricUnit.Count, value=1)
        return {"status": "dropped", "reason": "sync_gone"}

    # Build the S3 event-like message for the ingest Lambda
    obj = body.get("object", {})
    now = datetime.now(UTC).isoformat()

    # An S3 Batch Operations manifest task carries only key / version / bucket ARN, so the
    # sync processor forwards ``{"key": ...}`` with no size. Defaulting the size to 0 here
    # turned "unknown" into a hard zero that the Worker forwarded verbatim, and every
    # backfilled asset registered ``size_bytes = 0`` (rendering "0 B" on its
    # source_original representation) while also being classified against a zero size.
    # Omit what we do not know — the Worker resolves the authoritative size from
    # HeadObject, and an absent key leaves ``S3Object.size`` as None rather than 0.
    #
    # The key arrives decoded (the processor already ran ``unquote_plus`` on the S3 Batch
    # task's manifest key). The Worker reads an EventBridge S3 event, whose
    # ``detail.object.key`` is not URL-encoded, and does not decode it. Forward it as is.
    s3_object: dict[str, Any] = {"key": obj.get("key", "")}
    if obj.get("size") is not None:
        s3_object["size"] = obj["size"]
    if obj.get("eTag"):
        s3_object["etag"] = obj["eTag"]
    # The current S3 version (EventBridge spelling, so the Worker parses sync and
    # realtime events alike) and any older versions to import as history.
    if obj.get("versionId"):
        s3_object["version-id"] = obj["versionId"]

    # Simulate an EventBridge S3 event for the ingest handler. The source MUST be
    # ``aws.s3`` — the Worker's record handler skips any other source, so a sync-flavored
    # source would silently drop every relayed object. ``_origin: sync`` tags the batch as
    # a sync-origin ingest so the Worker excludes it from realtime health and routes any
    # failure into Human Review with ``origin=sync``.
    simulated_event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "region": body.get("region", "us-east-1"),
        "time": now,
        "_origin": "sync",
        **({"_history": obj["history"]} if obj.get("history") else {}),
        "detail": {
            "bucket": {"name": body.get("bucketName", "")},
            "object": s3_object,
        },
    }

    try:
        sqs.send_message(
            QueueUrl=target_queue_url,
            MessageBody=json.dumps(simulated_event),
            MessageAttributes={
                "syncJobId": {
                    "StringValue": job_id,
                    "DataType": "String",
                },
                "source": {
                    "StringValue": "sync-relay",
                    "DataType": "String",
                },
            },
        )
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") not in _QUEUE_GONE_CODES:
            raise
        # The connector's queues were torn down (a delete or a tenant erasure) while its
        # sync was running. Retrying cannot help: drop the object, not an error.
        logger.info(
            "Connector queue is gone; dropping the relayed object",
            extra={"connector_id": connector_id, "job_id": job_id, "queue_url": target_queue_url},
        )
        metrics.add_metric(name="RelayDropped", unit=MetricUnit.Count, value=1)
        return {"status": "dropped", "reason": "queue_gone"}

    metrics.add_metric(name="MessagesRelayed", unit=MetricUnit.Count, value=1)

    # Update sync job stats atomically. A retried object (re-queued from the sync's
    # failed list) was already counted as processed when it failed.
    if SYNC_JOB_TABLE and job_id and not body.get("retry"):
        try:
            table = dynamodb_resource.Table(SYNC_JOB_TABLE)
            table.update_item(
                Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
                UpdateExpression=(
                    "SET stats.total_objects_processed = "
                    "if_not_exists(stats.total_objects_processed, :zero) + :inc, "
                    "last_updated = :now"
                ),
                ExpressionAttributeValues={
                    ":inc": 1,
                    ":zero": 0,
                    ":now": now,
                },
            )
        except Exception as e:
            logger.warning(
                "Failed to update sync job stats",
                extra={"job_id": job_id, "error": str(e)},
            )

    return {"status": "relayed", "key": obj.get("key", "")}


@logger.inject_lambda_context()
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Relay Lambda handler — forwards sync messages to connector queues."""
    batch_size = len(event.get("Records", []))
    logger.info("Processing relay batch", extra={"batch_size": batch_size})
    metrics.add_metric(name="RelayBatchSize", unit=MetricUnit.Count, value=batch_size)

    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
