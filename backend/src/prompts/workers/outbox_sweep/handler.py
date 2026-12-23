"""Outbox sweeper for the prompts domain.

Republishes any prompt event whose outbox row its writer could not clear
(``shared_utilities.outbox.sweep``). A repeat carries the recorded ``event_id``, so
EventsV2 deduplicates it. Scheduled every minute by the prompts construct.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.outbox import sweep_and_report

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(_event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    return sweep_and_report(metrics)
