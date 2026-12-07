"""Execution → realtime envelope publisher (pipelines-owned).

Consumes ``media-lake.pipelines`` execution lifecycle events
(``ExecutionStarted`` / ``ExecutionCompleted`` / ``ExecutionFailed`` and the
``NodeRun*`` step events) and republishes each as a ``RealtimePublishRequested``
envelope (one per channel) via ``shared_utilities.publish_realtime``. The shared
websocket-transport fan-out then delivers each envelope to the WebSocket
connections subscribed to its channel.

This replaces the bespoke ``execution_realtime_handler`` that used to live in the
notifications package: the mapping now lives in the pipelines domain
(:mod:`pipelines.domain.realtime`) and the transport carries no per-domain code.
Payloads are lens-shaped by the mapper BEFORE publishing (the transport delivers
the envelope payload as-is), so asset-scope channels never receive full-graph
data.

Triggered directly by an EventBridge rule (best-effort; a realtime frame is
worthless once stale, so failures are logged, not retried into a poison loop).
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import publish_realtime
from shared_utilities.event_constants import EventSources

try:  # pragma: no cover - runtime path (domain layer unpacks at root)
    from domain.realtime import map_execution_event
except ImportError:  # pragma: no cover - local/test path
    from pipelines.domain.realtime import map_execution_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()


def _iter_records(event: dict[str, Any]):
    """Yield (detail_type, detail) from a direct EventBridge event or SQS batch."""
    records = event.get("Records")
    if records:
        for r in records:
            try:
                body = json.loads(r.get("body", "{}"))
            except (json.JSONDecodeError, TypeError):
                continue
            yield body.get("detail-type") or body.get("detailType") or "", body.get("detail", {})
    else:
        yield event.get("detail-type") or event.get("detailType") or "", event.get("detail", {})


def _process_event(detail_type: str, detail: dict[str, Any]) -> int:
    messages = map_execution_event(detail_type, detail)
    if not messages:
        return 0
    published = 0
    for msg in messages:
        event_id = publish_realtime(
            source=EventSources.PIPELINES,
            tenant_id=msg.tenant,
            channels=[msg.channel],
            message_type=msg.type,
            payload=msg.payload,
        )
        if event_id:
            published += 1
    metrics.add_metric(name="ExecutionRealtimePublished", unit=MetricUnit.Count, value=published)
    logger.info(
        "Published execution realtime envelopes",
        extra={"detail_type": detail_type, "channels": len(messages), "published": published},
    )
    return published


@tracer.capture_lambda_handler
@metrics.log_metrics
@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Republish pipelines execution events as realtime envelopes."""
    total = 0
    for detail_type, detail in _iter_records(event):
        if not detail_type:
            continue
        try:
            total += _process_event(detail_type, detail)
        except Exception:  # noqa: BLE001 — a bad event must not poison the batch
            logger.exception("Failed to publish execution realtime", extra={"dt": detail_type})
    return {"published": total}
