"""Notifications tenant erasure: the notifications table's subscriber to the tenant cascade delete.

When a tenant deletion is approved, the tenants domain publishes
``media-lake.tenants`` / ``TenantDeletionRequested``. This worker erases every row the
notifications table holds for that tenant and acknowledges with ``TenantDataErased``
(``domain="notifications"``) so audit's erasure verification can confirm completion.

What is erased: every partition under ``TENANT#{tenant}#USER#{user}``: the notifications
(``NOTIF#``), their idempotency shadows (``CLAIM#``), preferences (``PREF#``) and topic
subscriptions (``SUB#``). The table has no tenant index and the user ids are not known to
this domain, so the worker reads the table once by key prefix, a page at a time, and keeps
its position in a checkpoint row (``shared_utilities.tenant_erasure``). When the invocation
runs short of time the position is saved and the same event is queued again, so a table
bigger than one invocation still finishes, and a failure still retries and dead-letters.

Events arrive through a queue (``BufferedSubscription``: rule, queue, this Lambda). A record
that fails is reported in ``batchItemFailures``; the ack is published only after every row
is deleted and a bus that does not accept it fails the record. Deleting is idempotent, so
redelivery is safe. The ``default`` tenant is never erased.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities import tenant_erasure

from domain.events import TenantDataErased

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]


def _table() -> Any:
    name = os.environ.get("NOTIFICATIONS_TABLE_NAME", "")
    if not name:
        # Fail loud so the retry and the DLQ engage.
        raise RuntimeError("NOTIFICATIONS_TABLE_NAME not configured; cannot erase notifications")
    return boto3.resource("dynamodb").Table(name)


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """SQS batch of EventBridge envelopes; answers ``batchItemFailures``."""

    def handle(envelope: dict[str, Any], body: str) -> None:
        request = tenant_erasure.deletion_request(envelope)
        if request is None:
            _count("TenantErasureSkipped")
            return
        result = tenant_erasure.erase_tenant_rows(
            _table(),
            request.tenant_id,
            time_left=lambda: context.get_remaining_time_in_millis() / 1000,
        )
        _count("TenantNotificationRowsErased", result.deleted)
        if not result.complete:
            # Out of time: the position is saved; the same event continues on a fresh message.
            tenant_erasure.requeue_message(os.environ.get("ERASURE_QUEUE_URL", ""), body)
            _count("TenantErasureContinued")
            return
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
