"""Asset outbox sweep — scheduled every minute.

Publishes every asset event that was recorded with its change but not published by
the writer (the bus refused it, the call timed out, the function stopped), then clears
its row (``shared_utilities.outbox.sweep``). A repeat carries the recorded
``event_id``, so EventsV2 deduplicates it.

Metrics (namespace from ``POWERTOOLS_METRICS_NAMESPACE``):

* ``OutboxSwept`` — events this run published;
* ``OutboxPublishFailed`` — events the bus still refused (their rows stay);
* ``OutboxStuck`` — rows that failed at least ``STUCK_ATTEMPTS`` times, or cannot be
  read; the alarm on it pages, see ``runbook-asset-outbox``;
* ``OutboxOldestPendingSeconds`` — age of the oldest row still unpublished;
* ``OutboxSweepErrors`` — shards it could not read or publish to.

All carry ``service=asset-outbox-sweep``, the dimension the stack's alarms read
(``infra/stacks/asset_service_stack.py``, ``OUTBOX_SWEEP_SERVICE``).
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.outbox import sweep_and_report

#: The metrics dimension the alarms read; must equal the stack's ``OUTBOX_SWEEP_SERVICE``.
METRICS_SERVICE = "asset-outbox-sweep"

logger = Logger()
tracer = Tracer()
metrics = Metrics(service=METRICS_SERVICE)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return sweep_and_report(metrics)
