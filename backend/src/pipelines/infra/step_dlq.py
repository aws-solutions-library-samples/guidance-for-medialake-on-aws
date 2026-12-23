"""Step-failure dead-letter queue producer.

Sends :class:`domain.step_dlq.StepFailureRecord` messages to the pipeline's OWN
step-failure DLQ (a per-pipeline SQS queue provisioned at deploy). Called by
``execution_event_processor`` at terminal time for each failed step. Class-based
disposition (``auto_redrive`` / ``human_review``) travels on the message body
AND as a message attribute so a consumer can filter without parsing the body.
FIFO fields are included only for a ``.fifo`` queue (the current per-pipeline
queue is Standard).

Best-effort BY DESIGN (mirrors ``infra.event_queue``): the durable step/
execution rows are the source of truth, so a DLQ-send failure is logged +
metric'd and never fails terminal event processing. Depth alarms and the
scheduled reconciler are the backstops.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.step_dlq import StepFailureRecord

from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch

logger = Logger(child=True)

#: Legacy env-var fallback for the queue URL. The per-pipeline design resolves
#: the URL from the pipeline's ResourceManifest and passes it explicitly to
#: :func:`send_step_failures`, so this is normally unused; kept as a safety
#: fallback and to keep the function callable in isolation/tests.
_QUEUE_URL_ENV = "STEP_FAILURE_DLQ_URL"

_sqs_client = None


def _get_sqs():
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        import boto3

        _sqs_client = boto3.client("sqs")
    return _sqs_client


def send_step_failures(
    records: list[StepFailureRecord],
    *,
    queue_url: str | None = None,
    sqs_client: Any = None,
    raise_on_failure: bool = False,
) -> int:
    """Enqueue failed-step records to the DLQ in FIFO batches of 10.

    Returns the count sent. Unset queue URL → 0 (feature disabled). A send
    failure is logged and swallowed unless ``raise_on_failure`` is set.
    """
    if not records:
        return 0
    url = queue_url or os.environ.get(_QUEUE_URL_ENV, "")
    if not url:
        # Feature not enabled in this environment — no-op (safe to ship dark).
        return 0

    client = sqs_client or _get_sqs()
    # The per-pipeline step DLQ is a Standard queue; FIFO fields (MessageGroupId
    # / MessageDeduplicationId) are ONLY valid on a .fifo queue and are rejected
    # by a Standard queue. Detect from the URL suffix so the sender works for
    # both (a future FIFO variant would still get ordering + dedup).
    is_fifo = url.endswith(".fifo")
    # Each message is stamped with its record's tenant, so the batches are per tenant.
    by_tenant: dict[str, list[StepFailureRecord]] = {}
    for rec in records:
        by_tenant.setdefault(rec.tenant_id or PLATFORM_TENANT, []).append(rec)
    sent = 0
    for tenant_id, tenant_records in by_tenant.items():
        # SQS SendMessageBatch caps at 10.
        for start in range(0, len(tenant_records), 10):
            batch = tenant_records[start : start + 10]
            messages: list[dict[str, Any]] = []
            for rec in batch:
                message: dict[str, Any] = {
                    "body": json.dumps(rec.to_message()),
                    "attributes": {
                        "disposition": rec.disposition.value,
                        "error_class": rec.error_class,
                    },
                }
                if is_fifo:
                    # FIFO ordering per (execution, step); dedup on (…, attempt) so a
                    # duplicate terminal observation is idempotent.
                    message["group_id"] = rec.message_group_id()
                    message["deduplication_id"] = _dedup_id(rec)
                messages.append(message)
            try:
                (resp,) = send_message_batch(url, messages, tenant_id=tenant_id, client=client)
                failed = resp.get("Failed", []) or []
                sent += len(batch) - len(failed)
                if failed:
                    logger.warning(
                        "Step-DLQ batch had failures",
                        extra={"failed_count": len(failed), "queue_url": url},
                    )
                    if raise_on_failure:
                        raise RuntimeError(f"step-DLQ send failed for {len(failed)} records")
            except Exception:  # noqa: BLE001 — durable rows are the source of truth
                logger.exception("Failed to enqueue step failures to DLQ")
                if raise_on_failure:
                    raise
    return sent


def _dedup_id(rec: StepFailureRecord) -> str:
    """Content-addressed dedup id: same (execution, step, attempt) → one message."""
    return f"{rec.execution_id}:{rec.step_name}:{rec.attempt}"
