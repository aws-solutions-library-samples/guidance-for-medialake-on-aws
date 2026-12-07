"""Index assets worker — SQS batch processor for OpenSearch indexing."""

import json
from typing import Any

try:
    import logic  # Lambda runtime: the handler's directory is the import root
except ModuleNotFoundError:  # tests import as a package (backend/src/assets on path)
    from workers.index_assets import logic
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
    """Process one EventBridge envelope, from the live queue or the parked queue.

    A write that finds the tenant's index missing is parked rather than failed: the
    tenant's index is still provisioning, which the indexes service fixes in minutes.
    """
    envelope, previous = parked_writes.unwrap(json.loads(record.body))
    event_id = envelope["id"]
    detail_type = envelope["detail-type"]
    detail = envelope["detail"]
    # Snake_case only — all publishers emit ``tenant_id``.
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
    """Lambda handler for asset event indexing."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
