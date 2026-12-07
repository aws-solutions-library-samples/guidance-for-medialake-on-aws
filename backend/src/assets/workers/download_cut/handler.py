"""Download cutter — SQS consumer for ``cut`` steps (stills, crops, page ranges).

A separate function from the download worker because it carries the ffmpeg layer
(about 130 MB unpacked) and needs more memory and ``/tmp`` for a PDF, which the many
small zip steps do not. Each record is one file of one job; a permanent failure (a
source ffmpeg cannot read, a page past the end) settles that file as failed with its
reason, and the rest of the download carries on.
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
from infra.download_wiring import download_cut_worker

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    message = json.loads(record.body)
    if message.get("type") != "cut" or not message.get("tenant_id") or not message.get("job_id"):
        raise ValueError("not a download cut message")
    logger.append_keys(job_id=message["job_id"], step="cut", file_index=message.get("file_index"))
    download_cut_worker().handle(message)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )
