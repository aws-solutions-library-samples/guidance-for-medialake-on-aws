"""Auth's erasure of the ``authz-projection`` table.

EventBridge (``TenantDeletionRequested``) → SQS → this worker. It first writes the tenant's
erased marker, so the projection consumer drops later events of the tenant, then deletes every projection
row of the tenant (paged through the tenant index, see :mod:`projection_erasure`) and then
acknowledges with ``TenantDataErased{domain: "authz-projection", erasure_contract_version:
"1"}`` so the audit verifier can complete the tenant's erasure.

Failure handling, per record (partial batch response), like the projection consumer:

* A record that is not an event, or carries no usable tenant id, can never succeed. It is
  reported as failed, redelivered, and lands in the dead-letter queue where the alarm makes
  it visible. It is never acknowledged: an ack for data that was not erased would let the
  verifier pass.
* A run that cannot finish inside the invocation (a large tenant) or hits a DynamoDB error is
  reported as failed. The redelivery resumes where it stopped, because deleted rows are gone
  from the index.
* The ack is published only when the index is empty. A failed publish fails the record, and
  the redelivery erases nothing more and acknowledges again; acknowledging twice is safe.

This role is the only deleter on the table.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from projection_erasure import (
    ErasureIncomplete,
    TenantDataErased,
    erase_tenant,
    valid_tenant_id,
)

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"
TENANT_DELETION_REQUESTED = "TenantDeletionRequested"
TENANTS_SOURCE = "media-lake.tenants"

#: Stop starting pages when less than this is left, so the last batch and the ack fit.
SAFETY_MARGIN_MS = 20_000

_table: Any = None


def _get_table() -> Any:
    """The projection table, created on first use so importing has no side effects."""
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ[TABLE_ENV])
    return _table


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _tenant_of(envelope: Any) -> str:
    """The tenant of a ``TenantDeletionRequested`` event. Raises ``ValueError`` otherwise."""
    if not isinstance(envelope, dict):
        raise ValueError("message body must be a JSON object")
    if envelope.get("detail-type") != TENANT_DELETION_REQUESTED:
        raise ValueError(f"unexpected detail-type {envelope.get('detail-type')!r}")
    if envelope.get("source") != TENANTS_SOURCE:
        raise ValueError(f"{TENANT_DELETION_REQUESTED} must come from {TENANTS_SOURCE}")
    detail = envelope.get("detail")
    tenant_id = detail.get("tenant_id") if isinstance(detail, dict) else None
    if not valid_tenant_id(tenant_id):
        raise ValueError("detail.tenant_id must be a non-empty string without '#'")
    return tenant_id


def process(envelope: Any, *, context: LambdaContext | None) -> int:
    """Erase the event's tenant and acknowledge. Returns the rows this run deleted.

    Raises:
        ValueError: The event is unusable.
        ErasureIncomplete: Out of time; the redelivery resumes.
        Exception: A storage or publish failure.
    """
    tenant_id = _tenant_of(envelope)

    def has_time() -> bool:
        return context is None or context.get_remaining_time_in_millis() > SAFETY_MARGIN_MS

    deleted = erase_tenant(_get_table(), tenant_id, has_time=has_time)
    if publish_event(TenantDataErased(tenant_id=tenant_id, rows_deleted=deleted)) is None:
        # ``publish_event`` swallows a failed publish and returns None. Treat it as a
        # failure: an unacknowledged erasure must not look finished.
        raise RuntimeError("TenantDataErased could not be published")
    return deleted


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            deleted = process(json.loads(record.get("body") or ""), context=context)
        except ErasureIncomplete as exc:
            logger.warning(
                "Erasure ran out of time; the redelivery resumes", extra={"reason": str(exc)}
            )
            _count("ProjectionErasureResumed")
            failures.append({"itemIdentifier": message_id})
            continue
        except ValueError as exc:  # includes bad JSON
            logger.error(
                "Unusable erasure event; leaving it for the dead-letter queue",
                extra={"message_id": message_id, "reason": str(exc)},
            )
            _count("ProjectionErasureMalformed")
            failures.append({"itemIdentifier": message_id})
            continue
        except Exception:
            logger.exception("Projection erasure failed", extra={"message_id": message_id})
            _count("ProjectionErasureFailed")
            failures.append({"itemIdentifier": message_id})
            continue
        _count("ProjectionErasureAcknowledged")
        _count("ProjectionRowsErased", deleted)
    return {"batchItemFailures": failures}
