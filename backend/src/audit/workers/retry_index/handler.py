"""Retry index worker — re-indexes failed audit events from DynamoDB to OpenSearch."""

import json
from typing import Any

import repositories
import search_gateway
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import FgacDenial
from domain.exceptions import FgacDenialError

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Retry indexing a single audit event into the activity-events index."""
    payload = json.loads(record.body)
    event_id = payload["event_id"]
    tenant_id = payload["tenant_id"]

    audit_record = repositories.get_audit_record(tenant_id, event_id)
    if audit_record is None:
        logger.warning("Audit record not found for retry", extra={"event_id": event_id})
        return

    try:
        search_gateway.index_activity_event(audit_record)
    except FgacDenialError:
        # Non-retryable — ack message, publish denial event
        denial = FgacDenial(
            tenant_id=tenant_id,
            domain="audit",
            action="index",
            resource_scope="activity-event",
        )
        publish_event(denial)
        return  # ack — do NOT re-raise


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for audit retry indexing."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
