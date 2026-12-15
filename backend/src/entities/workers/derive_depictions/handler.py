"""Derive depictions worker — the production graph says where a story place was shot.

Consumes Entity Service events (``media-lake.entities``) via EventBridge → SQS:

- ``RelationshipCreated`` / ``RelationshipDeleted`` of ``uses-location``, ``uses-object``,
  ``represents``, ``set-in`` or ``scheduled-on`` (the ``omc-narrative-package`` contracts;
  a ``uses-object`` link counts only toward a production set);
- ``EntityUpdated`` / ``EntityMetadataUpdated`` / ``EntityDeleted`` of a production
  scene, narrative scene or shoot day (header, interior/exterior, shoot date);

and keeps one derived ``production-location|production-set —depicts→ narrative-location``
edge per pair that a production scene connects.
Everything else on the queue — including the ``depicts`` events this worker itself causes
— is a no-op.

Idempotent per record: a redelivered event recomputes the same pairs from the same graph
and converges, so partial batch failure is safe to retry.

"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext

try:  # Lambda runtime: the handler's directory is the import root
    from logic import process
except ModuleNotFoundError:  # tests import as a package
    from workers.derive_depictions.logic import process

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Reconcile the derived depictions one entity event may have changed."""
    envelope = json.loads(record.body)
    detail_type = str(envelope.get("detail-type") or "")
    detail: dict[str, Any] = envelope.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    if not tenant_id:
        raise ValueError(f"Missing tenant_id in event {envelope.get('id', 'unknown')}")
    outcomes = process(tenant_id, detail_type, detail)
    if outcomes:
        logger.info(
            "Derived depictions reconciled",
            extra={"tenant_id": tenant_id, "detail_type": detail_type, "outcomes": outcomes},
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler: one SQS batch of entity events."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
