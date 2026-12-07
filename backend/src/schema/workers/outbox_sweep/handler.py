"""Schema outbox sweep (the relay) — scheduled every minute.

Publishes every schema event that was recorded with its change but not published by the
writer (the bus refused it, the call timed out, the function stopped), then clears its
row (``shared_utilities.outbox.sweep``). A repeat carries the recorded ``event_id``, so
EventsV2 deduplicates it. Writers: the schema API (publish, deprecate, archive, block
status and presentation PATCH, copy, mount delete, crop lanes) and the catalog seeder.

Metrics (namespace from ``POWERTOOLS_METRICS_NAMESPACE``): ``OutboxSwept``,
``OutboxPublishFailed``, ``OutboxStuck``, ``OutboxOldestPendingSeconds`` and
``OutboxSweepErrors``, all with ``service=schema-outbox-sweep``, the dimension the
stack's alarms read (``infra/constructs/domain/schema_service.py``,
``SCHEMA_OUTBOX_SWEEP_SERVICE``). Runbook: ``runbook-asset-outbox`` (same mechanism).
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.outbox import sweep_and_report

#: The metrics dimension the alarms read; must equal the construct's constant.
METRICS_SERVICE = "schema-outbox-sweep"

logger = Logger()
tracer = Tracer()
metrics = Metrics(service=METRICS_SERVICE)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return sweep_and_report(metrics)
