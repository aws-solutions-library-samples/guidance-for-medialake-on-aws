"""Config tenant erasure: the config domain's subscriber to the tenant cascade delete.

When a tenant deletion is approved, the tenants domain publishes
``media-lake.tenants`` / ``TenantDeletionRequested``. This worker erases what the config
domain holds for that tenant and acknowledges with ``TenantDataErased``
(``domain="config"``) so audit's erasure verification can confirm completion.

**Rows.** Every item whose partition key is ``TENANT#{tenant}`` or starts with ``TENANT#{tenant}#`` in the config table: the tenant's settings and policies, collection types, search profiles and binding projections, and any other row filed under the tenant's partitions. The vectors content-index row (``CONTENTINDEX#vectors``) is the indexes domain's to delete. The table has no tenant index, so it is read once by key prefix, a page at a
time (``shared_utilities.tenant_erasure``), with the position saved in a checkpoint row. When
the invocation runs short of time the same event is queued again and the sweep continues from
the checkpoint. The ack is published only after the sweep finished, and a bus that does not
accept it fails the record. Everything here is idempotent. The ``default`` tenant is never erased.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import TenantDataErased

from shared_utilities import tenant_erasure

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]

TABLE_ENV = "CONFIG_TABLE_NAME"
#: Seconds kept back from the invocation for the requeue and the ack.
_MARGIN_SECONDS = 30.0


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _table() -> Any:
    name = os.environ.get(TABLE_ENV, "")
    if not name:
        # Fail loud so the retry and the DLQ engage.
        raise RuntimeError(f"{TABLE_ENV} is not configured; cannot erase the tenant's rows")
    return boto3.resource("dynamodb").Table(name)


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """SQS batch of EventBridge envelopes; answers ``batchItemFailures``."""

    def time_left() -> float:
        return context.get_remaining_time_in_millis() / 1000

    def handle(envelope: dict[str, Any], body: str) -> None:
        request = tenant_erasure.deletion_request(envelope)
        if request is None:
            _count("TenantErasureSkipped")
            return
        result = tenant_erasure.erase_tenant_rows(
            _table(), request.tenant_id, time_left=time_left, margin_seconds=_MARGIN_SECONDS
        )
        _count("ConfigRowsErased", result.deleted)
        if not result.complete:
            # Out of time: the position is saved; the same event continues on a fresh message.
            tenant_erasure.requeue_message(os.environ.get("ERASURE_QUEUE_URL", ""), body)
            _count("TenantErasureContinued")
            return
        logger.info(
            "Erased the config domain's data for a deleted tenant",
            extra={"tenant_id": request.tenant_id, "rows": result.total_deleted},
        )
        tenant_erasure.publish_ack(
            TenantDataErased(
                tenant_id=request.tenant_id,
                items_deleted=result.total_deleted,
                erasure_contract_version=request.contract_version,
            )
        )

    return tenant_erasure.run_batch(
        event, handle, on_malformed=lambda: _count("MalformedRecordsDropped")
    )
