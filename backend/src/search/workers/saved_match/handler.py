"""Search saved-match worker: documents that changed → hits and misses.

    Assets / Entities ──DocumentIndexed, DocumentDeleted──► EventBridge ──► SQS ──► this worker
                                                                                        │
                    read the document, percolate it, compare with its match state, emit
                                                                                        │
                                                   SavedMatchHit / SavedMatchMiss ──► EventBridge

The logic is in ``logic.py``. This module reads the SQS batch, reports a failed record to the
queue (partial batch response, so one bad event never holds back its batch-mates) and records the
metrics.

Failures:

* a **malformed** event cannot succeed on retry, but it is not dropped either: it is reported
  failed, redelivered and then dead-lettered, where the alarm and the escalator make it visible;
* a **document the index has not caught up with**, a **bus refusal**, and any storage or
  OpenSearch error are reported failed and retried the same way.

Metrics (namespace ``MediaLake``, dimension ``service``):

===========================  =====================================================================
``SavedMatchEvaluations``    Documents percolated.
``SavedMatchHits``           ``SavedMatchHit`` events emitted.
``SavedMatchMisses``         ``SavedMatchMiss`` events emitted.
``SavedMatchLagSeconds``     From the document event's own timestamp to the end of its evaluation.
``SavedMatchSkipped``        Events that needed no evaluation (no saved matches, stale, other kind).
``SavedMatchEventFailed``    Records reported failed, whatever the cause.
===========================  =====================================================================
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

try:  # Lambda loads handler.py as a top-level module; the suite imports the package.
    import logic
except ImportError:
    from workers.saved_match import logic

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_EVALUATED = (logic.Outcome.EVALUATED, logic.Outcome.DELETED, logic.Outcome.DOCUMENT_MISSING)


def _client() -> Any:
    from infra.search_gateway import _client as search_client

    return search_client()


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _record(result: logic.Result) -> None:
    if result.evaluated:
        _count("SavedMatchEvaluations")
    elif result.outcome not in _EVALUATED:
        _count("SavedMatchSkipped")
    if result.hits:
        _count("SavedMatchHits", result.hits)
    if result.misses:
        _count("SavedMatchMisses", result.misses)
    if result.lag_seconds is not None and result.outcome in _EVALUATED:
        metrics.add_metric(
            name="SavedMatchLagSeconds", unit=MetricUnit.Seconds, value=result.lag_seconds
        )


def process_message(body: str, client: Any, *, sleep=None) -> logic.Result:
    """Apply one SQS message body (the EventBridge envelope)."""
    try:
        envelope = json.loads(body or "")
    except ValueError as exc:
        raise logic.MalformedEvent(f"body is not JSON: {exc}") from exc
    if not isinstance(envelope, dict):
        raise logic.MalformedEvent("body must be a JSON object")
    event = logic.parse_event(str(envelope.get("detail-type") or ""), envelope.get("detail"))
    kwargs = {"sleep": sleep} if sleep is not None else {}
    return logic.process(event, client=client, **kwargs)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    client: Any = None
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            if client is None:
                client = _client()
            _record(process_message(record.get("body") or "", client))
        except logic.MalformedEvent as exc:
            logger.error(
                "Malformed document event; leaving it for the dead-letter queue",
                extra={"message_id": message_id, "reason": str(exc)},
            )
            _count("SavedMatchEventFailed")
            failures.append({"itemIdentifier": message_id})
        except Exception:
            logger.exception("Saved-match evaluation failed", extra={"message_id": message_id})
            _count("SavedMatchEventFailed")
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
