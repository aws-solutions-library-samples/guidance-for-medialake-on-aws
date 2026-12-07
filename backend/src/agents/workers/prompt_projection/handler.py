"""prompt_projection worker — the consumer.

An EventBridge rule on source ``media-lake.prompts`` delivers the four detail
types through a BufferedSubscription: SQS ``Records`` whose
bodies are the events. Each event is folded into the PromptTemplateRef
projection, once per event id (``domain.prompt_projection.apply_event``). A
record that fails is reported in ``batchItemFailures``, so only it is retried and
then lands in the queue's DLQ; a body that is not an event is refused (logged,
never retried). A bare EventBridge event is still folded, and raises on failure.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_store = None


def _projection():
    global _store
    if _store is None:
        from infra.fabric_repositories import PromptTemplateRefRepository

        _store = PromptTemplateRefRepository()
    return _store


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    if "Records" in event:
        return _batch(event["Records"])
    return _fold(event)


def _batch(records: list[dict[str, Any]]) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    changed = refused = 0
    for record in records:
        message_id = str(record.get("messageId", ""))
        try:
            body = json.loads(record.get("body") or "")
        except (TypeError, ValueError):
            body = None
        if not isinstance(body, dict):
            refused += 1
            logger.warning("prompt event record is not an event", extra={"message_id": message_id})
            continue
        try:
            changed += 1 if _fold(body)["changed"] else 0
        except Exception:  # noqa: BLE001 — transient; retry this record only
            logger.exception(
                "prompt event failed; it will be retried", extra={"message_id": message_id}
            )
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures, "changed": changed, "refused": refused}


def _fold(event: dict[str, Any]) -> dict[str, Any]:
    from domain import prompt_projection

    changed = prompt_projection.apply_event(_projection(), event)
    detail_type = event.get("detail-type", "")
    logger.info("prompt event", extra={"detail_type": detail_type, "changed": changed})
    if changed:
        metrics.add_metric(name="PromptProjectionChanges", unit=MetricUnit.Count, value=1)
    return {"changed": changed}
