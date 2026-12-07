"""Queue-stats sampling — pure decision/shaping logic (no AWS imports).

The connectors domain pushes live queue/DLQ depth gauges to the generalized
realtime WebSocket transport (``connectors:tenant:{tenantId}`` channel, message
type ``connector.queue_stats``). Sampling is EVENT-DRIVEN (ObjectIngested, DLQ
mutations, sync lifecycle — no fast polling loop) and debounced per connector so
an ingest burst collapses to at most ~one sample per second:

- An event that WINS the debounce slot samples the depths and publishes.
- An event that LOSES schedules at most ONE trailing resample (~2s later), so
  the final post-burst state (e.g. queue drained to 0) is always published even
  when the last event of a burst loses the debounce. Convergence: the last
  event either wins (sampled) or a trailing sample strictly after it fires.
- The 5-minute liveness probe re-samples as a floor for paused/quiet
  connectors whose queues change without emitting events.

AWS adapters live in ``infra.queue_stats_gateway``; this module is pure.
"""

from __future__ import annotations

from typing import Any

#: Minimum interval between event-driven samples for one connector.
DEBOUNCE_MS = 1_000
#: Delay before a trailing resample fires after a lost debounce.
TRAILING_DELAY_SECONDS = 2
#: Wire message type on the realtime channel.
QUEUE_STATS_MESSAGE_TYPE = "connector.queue_stats"


def tenant_channel(tenant_id: str) -> str:
    """The tenant-broadcast realtime channel for connector updates."""
    return f"connectors:tenant:{tenant_id}"


def parse_trigger(body: dict[str, Any]) -> tuple[str, str, bool] | None:
    """Extract ``(tenant_id, connector_id, trailing)`` from one trigger record.

    Accepts three shapes (all arrive on the sampler's SQS trigger queue):
    - An EventBridge event: ``{"detail": {...}}`` with snake_case detail
      (harness ``ObjectIngested``) or camelCase detail (API-published events
      like the platform inbox's ``DlqEventReplayed`` — see
      ``api.events.EventPublisher``).
    - A trailing marker the worker sent itself:
      ``{"trailing": true, "tenant_id": ..., "connector_id": ...}``.

    Returns ``None`` for records missing either id (never raises).
    """
    if body.get("trailing") is True:
        tenant = body.get("tenant_id") or ""
        connector = body.get("connector_id") or ""
        return (tenant, connector, True) if tenant and connector else None

    detail = body.get("detail")
    if not isinstance(detail, dict):
        return None
    tenant = detail.get("tenant_id") or detail.get("tenantId") or ""
    connector = detail.get("connector_id") or detail.get("connectorId") or ""
    return (tenant, connector, False) if tenant and connector else None


def dedupe_targets(targets: list[tuple[str, str, bool]]) -> list[tuple[str, str, bool]]:
    """Collapse one batch to a single trigger per connector, trailing-wins.

    A batch may carry many events for the same connector; sampling once covers
    them all (the sample reads live depths, not per-event deltas). If ANY
    record for a connector is a trailing marker, the survivor is trailing
    (forced sample) — a trailing marker must never be swallowed by an ordinary
    event that could lose the debounce.
    """
    by_key: dict[tuple[str, str], bool] = {}
    order: list[tuple[str, str]] = []
    for tenant, connector, trailing in targets:
        key = (tenant, connector)
        if key not in by_key:
            order.append(key)
            by_key[key] = trailing
        else:
            by_key[key] = by_key[key] or trailing
    return [(t, c, by_key[(t, c)]) for t, c in order]


def build_item_stats(
    *,
    queue_depth: int,
    sqs_dlq_depth: int,
    lambda_dlq_depth: int,
    human_review_pending: int,
    sampled_at: str,
) -> dict[str, Any]:
    """The snake_case ``queue_stats`` map stamped on the connector item."""
    return {
        "queue_depth": queue_depth,
        "sqs_dlq_depth": sqs_dlq_depth,
        "lambda_dlq_depth": lambda_dlq_depth,
        "human_review_pending": human_review_pending,
        "sampled_at": sampled_at,
    }


def build_realtime_payload(connector_id: str, stats: dict[str, Any]) -> dict[str, Any]:
    """The camelCase wire payload for the ``connector.queue_stats`` message.

    camelCase because the frontend consumes this frame directly (the WS frame
    is delivered verbatim — the generic fanout applies no key conversion),
    matching the camelCase REST wire the connectors UI already reads.
    """
    return {
        "connectorId": connector_id,
        "queueDepth": stats.get("queue_depth", 0),
        "sqsDlqDepth": stats.get("sqs_dlq_depth", 0),
        "lambdaDlqDepth": stats.get("lambda_dlq_depth", 0),
        "humanReviewPending": stats.get("human_review_pending", 0),
        "sampledAt": stats.get("sampled_at", ""),
    }
