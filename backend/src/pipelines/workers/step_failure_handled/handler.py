"""Record a tolerated step failure on its step row.

Delivery: EventBridge (``source: media-lake.pipelines``, ``detail-type:
StepFailureHandled``) → SQS → this handler, with ``report_batch_item_failures``.
For each event it finds the failed step row (``domain.failure_handled``) and
stamps ``failure_handled`` on it.

The state machine publishes the event right after the Catch, and the SFN history
ingest writes the step row on its own schedule, so the row can be missing for
a while. That message is returned as a batch item failure, and its visibility is
cut to ``RETRY_AFTER_SECONDS`` so it comes back in seconds rather than after the
queue's 330 s visibility timeout (seen live: the marker took six minutes to land).
After the queue's maxReceiveCount it goes to the DLQ, which alarms. A malformed
event is logged and dropped: redelivery cannot fix it.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.failure_handled import (
    failure_handled_marker,
    needs_status_correction,
    pick_handled_step,
)

logger = Logger()
metrics = Metrics(namespace=os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Pipelines"))

EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")

_REQUIRED = ("tenant_id", "execution_id", "step", "node_instance_id")
#: How soon a message whose step row is not there yet is redelivered.
RETRY_AFTER_SECONDS = 20
_sqs = None


def _retry_soon(message: dict[str, Any]) -> None:
    """Shorten the message's visibility so it is retried soon. Best effort."""
    global _sqs  # noqa: PLW0603 — lazy client
    arn = str(message.get("eventSourceARN") or "")
    handle = message.get("receiptHandle")
    parts = arn.split(":")
    if len(parts) != 6 or not handle:
        return
    _, _, _, region, account, name = parts
    try:
        if _sqs is None:
            import boto3  # noqa: PLC0415

            _sqs = boto3.client("sqs", region_name=region)
        _sqs.change_message_visibility(
            QueueUrl=f"https://sqs.{region}.amazonaws.com/{account}/{name}",
            ReceiptHandle=handle,
            VisibilityTimeout=RETRY_AFTER_SECONDS,
        )
    except Exception:  # noqa: BLE001 — falls back to the queue's visibility timeout
        logger.debug("Could not shorten the retry", exc_info=True)


class StepNotRecordedYet(Exception):
    """The failed step row is not written yet; redeliver."""


def _repository() -> Any:
    from infra.repositories import ExecutionRepository  # noqa: PLC0415

    return ExecutionRepository(EXECUTIONS_TABLE)


def record(detail: dict[str, Any], repository: Any) -> bool:
    """Stamp the event on its step row. ``False`` for an event that cannot apply.

    Raises :class:`StepNotRecordedYet` when the failed row is not there yet.
    """
    missing = [k for k in _REQUIRED if not detail.get(k)]
    if missing:
        logger.error("StepFailureHandled without %s; dropped", missing, extra={"detail": detail})
        metrics.add_metric(name="StepFailureHandledDropped", unit=MetricUnit.Count, value=1)
        return False
    tenant_id = str(detail["tenant_id"])
    execution_id = str(detail["execution_id"])
    row = pick_handled_step(
        repository.list_step_executions(tenant_id, execution_id),
        step=str(detail["step"]),
        node_instance_id=str(detail["node_instance_id"]),
    )
    if row is None:
        raise StepNotRecordedYet(f"{execution_id}/{detail['step']}")
    applied = repository.set_step_failure_handled(
        tenant_id,
        execution_id,
        row.step_name,
        row.attempt,
        failure_handled=failure_handled_marker(detail),
        mark_failed=needs_status_correction(row),
    )
    if not applied:  # deleted between the read and the write
        raise StepNotRecordedYet(f"{execution_id}/{row.step_name}")
    metrics.add_metric(name="StepFailureHandledRecorded", unit=MetricUnit.Count, value=1)
    return True


def process(event: dict[str, Any], repository: Any | None = None) -> dict[str, Any]:
    repo = repository if repository is not None else _repository()
    failures: list[dict[str, str]] = []
    for message in event.get("Records") or []:
        message_id = message.get("messageId", "")
        try:
            body = json.loads(message.get("body") or "{}")
        except ValueError:
            logger.error(
                "Unparseable StepFailureHandled message; dropped", extra={"id": message_id}
            )
            continue
        detail = body.get("detail") if isinstance(body.get("detail"), dict) else {}
        try:
            record(detail, repo)
        except StepNotRecordedYet as exc:
            logger.info("Step row not recorded yet; will retry", extra={"step": str(exc)})
            _retry_soon(message)
            failures.append({"itemIdentifier": message_id})
        except Exception:
            logger.exception("Recording StepFailureHandled failed", extra={"id": message_id})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


@metrics.log_metrics
@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return process(event)
