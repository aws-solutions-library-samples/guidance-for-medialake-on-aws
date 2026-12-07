"""Activity relay — scheduled sweeper (the durable path).

Delivers Activity rows still pending a sink after a grace period, found through
the sinks' sparse indexes. It does not depend on the stream: rows whose stream
records expired (24 hours), or whose delivery kept failing, are delivered here.
Publishes the age of the oldest pending row per sink, which the relay alarm uses.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

try:
    import logic
    import sinks as sinks_module
except ModuleNotFoundError:
    from workers.activity_relay import logic
    from workers.activity_relay import sinks as sinks_module

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Rows younger than this belong to the stream; the sweeper leaves them alone.
GRACE_SECONDS = int(os.environ.get("ACTIVITY_RELAY_GRACE_SECONDS", "120"))
#: Rows delivered per sink per run — bounded so a large backlog drains over runs.
BATCH = int(os.environ.get("ACTIVITY_RELAY_SWEEP_BATCH", "500"))


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sweep(now: datetime | None = None, sinks: logic.Sinks | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    sinks = sinks or sinks_module.default_sinks()
    cutoff = _stamp(now - timedelta(seconds=GRACE_SECONDS))
    summary: dict[str, Any] = {}
    for sink in logic.SINKS:
        coords = logic.pending_coordinates(sinks.table, sink, older_than=cutoff, limit=BATCH)
        rows = logic.load_rows(sinks.table, coords)
        failed = logic.deliver(rows, sinks) if rows else []
        oldest = min((str(r.get("occurred_at") or "") for r in rows), default="")
        age = 0.0
        if oldest:
            age = (
                now - datetime.strptime(oldest, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
            ).total_seconds()
        metrics.add_metric(
            name=f"ActivityPendingOldestAge_{sink}", unit=MetricUnit.Seconds, value=age
        )
        metrics.add_metric(
            name=f"ActivitySwept_{sink}", unit=MetricUnit.Count, value=len(rows) - len(failed)
        )
        summary[sink] = {
            "pending": len(coords),
            "delivered": len(rows) - len(failed),
            "failed": len(failed),
        }
    logger.info("Activity relay sweep", extra=summary)
    return summary


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return sweep()
