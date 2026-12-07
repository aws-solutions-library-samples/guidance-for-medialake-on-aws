"""Download sweep — scheduled every minute.

HEADs every archived object whose next restore check is due, advances jobs whose
last file came back, and fails jobs that stopped making progress. Checks are spaced
per retrieval tier (Expedited every minute, Standard every 15, Bulk every 30), so the
one-minute schedule only does real work when something is actually due.
"""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.download_wiring import download_worker

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    result = download_worker().sweep()
    for name, value in result.items():
        metrics.add_metric(name=f"DownloadSweep{name.title()}", unit=MetricUnit.Count, value=value)
    logger.info("download sweep finished", extra=result)
    return result
