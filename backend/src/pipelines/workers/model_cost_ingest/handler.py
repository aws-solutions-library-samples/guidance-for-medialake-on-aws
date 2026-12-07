"""Model-cost ingest (news-persona decomposition, story E-3).

Projects the Models Service's ``ModelInvoked`` events into the Pipelines domain as
one ledger row per invocation (``EXEC#{execution_id}#MODELCOST#{invocation_id}``),
so an execution's — and a correlation's — model spend can be read from the
executions table without reaching into the Models Service's own 7-day records.

WHY AN EVENT PROJECTION AND NOT A READ. The Models Service invocation record has a
7-day TTL and lives in another domain's table; executions are retained for the hot
window (default 90 days) and then archived. A cost surface that read the Models
table directly would go blank after a week and would couple two domains through
storage. Consuming the event keeps the retention aligned with executions and keeps
the coupling at the contract: ``callerContext.executionId``, which the node
middleware already sends.

IDEMPOTENCY. EventBridge is at-least-once. The repository's conditional put on the
invocation id makes a redelivery a no-op, and there is deliberately no running
aggregate to drift — readers sum rows.

UNATTRIBUTED INVOCATIONS. Agents and console callers invoke models too; those
events carry no ``executionId`` and are not pipeline spend. They are counted
(``ModelInvokedUnattributed``) and dropped, not treated as failures.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.model_cost import model_cost_from_event_detail

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

MODEL_INVOKED = "ModelInvoked"

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
_repo = None


def _get_execution_repository():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import ExecutionRepository

        _repo = ExecutionRepository(_EXECUTIONS_TABLE)
    return _repo


def process_record(record: dict[str, Any]) -> bool:
    """Project one SQS-wrapped EventBridge record. Returns True when a NEW ledger
    row was written; False for redeliveries, other detail-types and
    unattributed invocations. Raises on a storage error so the record is retried."""
    body = json.loads(record.get("body") or "{}")
    if body.get("detail-type") != MODEL_INVOKED:
        return False
    detail = body.get("detail")
    if not isinstance(detail, dict):
        return False

    ledger_row = model_cost_from_event_detail(detail)
    if ledger_row is None:
        metrics.add_metric(name="ModelInvokedUnattributed", unit="Count", value=1)
        return False

    written = _get_execution_repository().put_model_cost(ledger_row.tenant_id, ledger_row)
    if not written:
        metrics.add_metric(name="ModelInvokedRedelivered", unit="Count", value=1)
        logger.debug(
            "ModelInvoked already projected",
            extra={
                "execution_id": ledger_row.execution_id,
                "invocation_id": ledger_row.invocation_id,
            },
        )
        return False
    if ledger_row.unpriced:
        metrics.add_metric(name="ModelInvokedUnpriced", unit="Count", value=1)
    return True


def process_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Process a batch, reporting per-record failures so only those retry."""
    written = 0
    failures: list[dict[str, str]] = []
    for record in records:
        try:
            if process_record(record):
                written += 1
        except Exception:  # noqa: BLE001 — a storage fault on one record must not lose the batch
            logger.exception("Failed to project ModelInvoked event")
            failures.append({"itemIdentifier": record.get("messageId", "")})
    return {"written": written, "batchItemFailures": failures}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS entry point — project model invocations onto their executions."""
    result = process_records(event.get("Records", []))
    logger.info(
        "Projected model invocations",
        extra={"written": result["written"], "failed": len(result["batchItemFailures"])},
    )
    return result
