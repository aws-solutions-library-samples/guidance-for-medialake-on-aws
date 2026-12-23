"""Usage-aggregate worker — DynamoDB-Streams-triggered daily rollup aggregator.

On each ``INSERT`` of a raw execution record, applies atomic ``ADD`` deltas to
the per-prompt and per-tenant daily rollup items so ``GET /usage`` reads
pre-aggregated items rather than scanning raw records.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from infra.executions_repository import ExecutionsRepository
from logic import execution_to_delta

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_TABLE_NAME = os.environ.get("PROMPT_EXECUTIONS_TABLE_NAME", "")
_deserializer = TypeDeserializer()
_repo: ExecutionsRepository | None = None


def _repository() -> ExecutionsRepository:
    global _repo
    if _repo is None:
        _repo = ExecutionsRepository(_TABLE_NAME)
    return _repo


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Aggregate raw execution-record INSERTs into daily rollups."""
    failures: list[dict[str, str]] = []
    repo = _repository()

    for record in event.get("Records", []):
        if record.get("eventName") != "INSERT":
            continue
        new_image = record.get("dynamodb", {}).get("NewImage")
        if not new_image:
            continue
        try:
            item = _deserialize(new_image)
            delta = execution_to_delta(item)
            if delta is None:
                continue
            tenant_id, prompt_id, day, deltas = delta
            repo.apply_rollup(
                tenant_id, prompt_id, day, deltas, execution_id=str(item.get("execution_id") or "")
            )
        except Exception:
            seq = record.get("dynamodb", {}).get("SequenceNumber", "")
            logger.exception("Failed to aggregate execution record", extra={"seq": seq})
            if seq:
                failures.append({"itemIdentifier": seq})

    return {"batchItemFailures": failures}
