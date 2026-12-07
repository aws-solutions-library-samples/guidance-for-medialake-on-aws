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


#: Which OpenSearch projection a retry message asks for. The indexer enqueues
#: ``stream: "activity"`` when the activity-logs write failed and omits the key
#: for the audit-logs write. Anything else is a malformed message.
_STREAM_INDEXERS = {
    "audit": ("index_audit_event", "audit-event"),
    "activity": ("index_activity_event", "activity-event"),
}


def record_handler(record: SQSRecord) -> None:
    """Retry indexing a single audit event into the stream the message names."""
    payload = json.loads(record.body)
    event_id = payload["event_id"]
    tenant_id = payload["tenant_id"]
    stream = payload.get("stream") or "audit"
    if stream not in _STREAM_INDEXERS:
        # Raising fails this record in the partial-batch response → DLQ, instead
        # of "retrying" by writing the wrong projection and acking.
        raise ValueError(f"Unknown retry stream {stream!r} for event {event_id}")
    indexer_name, resource_scope = _STREAM_INDEXERS[stream]
    # Looked up at call time so the gateway stays patchable in tests.
    index = getattr(search_gateway, indexer_name)

    audit_record = repositories.get_audit_record(tenant_id, event_id)
    if audit_record is None:
        logger.warning(
            "Audit record not found for retry", extra={"event_id": event_id, "stream": stream}
        )
        return

    try:
        index(audit_record)
    except FgacDenialError:
        # Non-retryable — ack message, publish denial event
        denial = FgacDenial(
            tenant_id=tenant_id,
            domain="audit",
            action="index",
            resource_scope=resource_scope,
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
