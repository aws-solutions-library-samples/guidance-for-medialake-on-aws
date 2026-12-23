"""Canonical-event queue producer helper.

Used by the two DIRECT canonical-event producers (``sfn_events_ingest``,
``execution_event_processor``); the stream dispatcher carries its own copy of
the same batching logic. Per-pipeline runtime roles never get this queue —
runtime-originated facts arrive stream-derived.

Best-effort by DESIGN at the call sites that own durable rows: a failed
enqueue must never fail the row write that is the source of truth (the
reconciler's coverage sweep is what makes the gap visible), so callers choose
whether to raise via ``raise_on_failure``.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch

logger = Logger(child=True)

_QUEUE_URL_ENV = "PLAYBACK_EVENTS_QUEUE_URL"
_sqs_client = None


def _get_sqs():
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        import boto3

        _sqs_client = boto3.client("sqs")
    return _sqs_client


def send_canonical_events(
    events: list[dict[str, Any]],
    *,
    queue_url: str | None = None,
    sqs_client: Any = None,
    raise_on_failure: bool = False,
) -> int:
    """Enqueue canonical events in SQS batches of 10; returns the count sent.

    With ``raise_on_failure=False`` (the durable-row producers' mode) a
    failure is logged + metric'd and the caller's row write stands — coverage
    reconciliation surfaces the gap. With ``True`` (stream consumers that can
    retry cheaply) a partial failure raises.
    """
    if not events:
        return 0
    url = queue_url or os.environ.get(_QUEUE_URL_ENV, "")
    if not url:
        logger.error(
            "Canonical-event queue not configured; events not enqueued",
            extra={"count": len(events)},
        )
        if raise_on_failure:
            raise RuntimeError(f"{_QUEUE_URL_ENV} is not configured")
        return 0

    sqs = sqs_client or _get_sqs()
    # Each message is stamped with its own event's tenant, so the batches are per tenant.
    by_tenant: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_tenant.setdefault(event.get("tenant_id") or PLATFORM_TENANT, []).append(event)
    sent = 0
    for tenant_id, tenant_events in by_tenant.items():
        for start in range(0, len(tenant_events), 10):
            chunk = tenant_events[start : start + 10]
            try:
                (resp,) = send_message_batch(
                    url,
                    [{"body": json.dumps(event, default=str)} for event in chunk],
                    tenant_id=tenant_id,
                    client=sqs,
                )
            except Exception:
                logger.exception("Canonical-event enqueue failed", extra={"count": len(chunk)})
                if raise_on_failure:
                    raise
                continue
            failed = resp.get("Failed", [])
            sent += len(chunk) - len(failed)
            if failed:
                logger.error(
                    "Canonical-event enqueue partial failure", extra={"failed": len(failed)}
                )
                if raise_on_failure:
                    raise RuntimeError(f"Failed to enqueue {len(failed)} canonical events")
    return sent
