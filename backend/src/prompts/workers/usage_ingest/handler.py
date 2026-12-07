"""Usage-ingest worker — SQS-triggered writer of prompt execution records.

EventBridge rules route ``PromptExecuted`` / ``ModelInvoked`` to an SQS queue;
this worker normalizes both shapes and writes idempotently (on ``execution_id``)
to the prompt-executions table. A Prompt Service outage only delays usage — it
never fails or slows a model invocation. Returns SQS partial-batch failures so
unprocessable messages retry then land in the DLQ.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.executions_repository import ExecutionsRepository
from logic import normalize_event, parse_sqs_body

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_TABLE_NAME = os.environ.get("PROMPT_EXECUTIONS_TABLE_NAME", "")
_repo: ExecutionsRepository | None = None


def _repository() -> ExecutionsRepository:
    global _repo
    if _repo is None:
        _repo = ExecutionsRepository(_TABLE_NAME)
    return _repo


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Process an SQS batch of usage events, returning partial-batch failures."""
    failures: list[dict[str, str]] = []
    repo = _repository()

    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            envelope = parse_sqs_body(record.get("body", ""))
            if envelope is None:
                logger.warning("Skipping unparseable SQS message", extra={"messageId": message_id})
                continue
            normalized = normalize_event(envelope)
            if normalized is None:
                # Not a prompt-bearing event — acknowledge (no retry).
                continue
            repo.put_execution(normalized)
        except Exception:  # retry via SQS + DLQ
            logger.exception("Failed to ingest usage event", extra={"messageId": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures}
