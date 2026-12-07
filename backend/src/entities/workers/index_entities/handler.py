"""Index entities worker — SQS batch processor for OpenSearch indexing.

Consumes Entity events (via EventBridge → SQS) and projects them into the tenant's
``entities`` content index, feeding attribute search and the identity-resolution Pass-1
keyword recall. A write that finds the index missing is parked, not failed.
"""

import json
from typing import Any

try:
    import logic  # Lambda runtime: the handler's directory is the import root
except ModuleNotFoundError:  # tests import as a package (backend/src/entities on path)
    from workers.index_entities import logic
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import parked_writes

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Process one EventBridge envelope, from the live queue or the parked queue."""
    envelope, previous = parked_writes.unwrap(json.loads(record.body))
    event_id = envelope["id"]
    detail_type = envelope["detail-type"]
    detail = envelope["detail"]
    tenant_id = detail.get("tenant_id")

    if not tenant_id:
        raise ValueError(f"Missing tenant identifier in event {event_id}")

    try:
        logic.process_event(event_id, tenant_id, detail_type, detail)
    except Exception as exc:  # noqa: BLE001 - on_write_failure re-raises all but a missing index
        parked_writes.on_write_failure(
            exc, envelope, tenant_id=tenant_id, previous=previous, metrics=metrics
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for entity event indexing."""
    # Per-invocation memos only. A warm container must not carry a type's
    # `thumbnail_field` across invocations — a schema publish would leave stale key art
    # served for an unbounded, invisible period.
    logic.reset_caches()
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
