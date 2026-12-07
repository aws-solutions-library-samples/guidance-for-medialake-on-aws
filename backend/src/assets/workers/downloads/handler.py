"""Download worker — SQS consumer for every download job step.

Each record body is one step (``restore``, ``plan``, ``crc``, ``assemble``, ``parts``,
``cleanup``); see ``domain.download_worker``. Records fail individually
(``ReportBatchItemFailures``): a transient S3 or DynamoDB error retries just that step,
and a permanent one (a source object gone or changed, access denied) fails the job
with a reason the user sees instead of retrying forever.
"""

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
from infra.download_wiring import download_worker

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    message = json.loads(record.body)
    if not message.get("tenant_id") or not message.get("job_id"):
        raise ValueError("download message is missing tenant_id or job_id")
    logger.append_keys(job_id=message["job_id"], step=message.get("type"))
    download_worker().handle(message)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Process a batch of download steps."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
