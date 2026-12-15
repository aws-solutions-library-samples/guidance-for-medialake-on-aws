"""Index audit events worker — SQS batch processor."""

import json
from typing import Any

import logic
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Process a single SQS record containing an EventBridge envelope."""
    envelope = json.loads(record.body)
    event_id = envelope["id"]
    source = envelope["source"]
    detail_type = envelope["detail-type"]
    detail = envelope["detail"]
    timestamp = envelope["time"]
    # After the snake_case refactor all publishers emit ``tenant_id``
    # directly in the EventBridge ``detail`` payload (
    # Properties →), so the dual-casing fallback is no longer
    # necessary.
    tenant_id = detail.get("tenant_id")

    if not tenant_id:
        raise ValueError(f"Missing tenant identifier in event {event_id}")

    logic.process_event(event_id, tenant_id, source, detail_type, detail, timestamp)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for audit event indexing."""
    logic.begin_batch()
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
