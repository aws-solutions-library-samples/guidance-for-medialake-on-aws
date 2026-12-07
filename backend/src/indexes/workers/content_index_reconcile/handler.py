"""The content-index reconciler: one FIFO message at a time (design 7.4).

It consumes its family's reconcile FIFO queue, whose ``MessageGroupId`` is
``{family}#{tenant}``, so runs for one tenant are strictly serial and a publish that lands
during a run waits behind it. Partial batch failures are reported, so one tenant's failed
run never redelivers another tenant's message.

Every OpenSearch call this worker makes goes through ``shared_utilities.content_indexes``;
it runs as the ``indexes-reconcile`` FGAC category role.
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

from shared_utilities import background_middleware

try:  # Lambda runtime: the handler's directory is the import root
    import logic
except ModuleNotFoundError:  # tests import the worker as a package
    from workers.content_index_reconcile import logic

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Reconcile one (family, tenant); raising redelivers only this record."""
    logic.process_message(json.loads(record.body), metrics=metrics)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler: the family's reconcile FIFO queue."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
