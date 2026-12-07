"""Connector outbox sweep — scheduled every minute.

Publishes every connector lifecycle event that was recorded with its change but not
published by the writer, then clears its row (``shared_utilities.outbox``). Metrics
carry ``service=connector-outbox-sweep``, the dimension the connectors stack's alarms
read; see ``openwiki/runbooks/runbook-asset-outbox.md`` (same mechanism, the
``connector-outbox`` table).
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.outbox import sweep_and_report

METRICS_SERVICE = "connector-outbox-sweep"

logger = Logger()
tracer = Tracer()
metrics = Metrics(service=METRICS_SERVICE)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return sweep_and_report(metrics)
