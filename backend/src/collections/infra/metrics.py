"""Collections business metrics, in one namespace and under one service dimension.

``domain`` code records a metric through a callable; this is the CloudWatch one. It uses an
explicit namespace and ``service`` dimension rather than the function's own, so an alarm in the
Collections stack can name the metric without knowing which function wrote it.
``CollectionsService.METRIC_NAMESPACE`` / ``METRIC_SERVICE`` in ``infra/constants`` carry the
same two strings (``infra/tests`` checks that they agree).
"""

from __future__ import annotations

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, single_metric

logger = Logger(child=True)

METRIC_NAMESPACE = "MediaLake/Collections"
METRIC_SERVICE = "collections"


def record(name: str, value: int = 1) -> None:
    """Record a count. Never raises: a metric is not worth failing a request."""
    try:
        with single_metric(
            name=name, unit=MetricUnit.Count, value=value, namespace=METRIC_NAMESPACE
        ) as metric:
            metric.add_dimension(name="service", value=METRIC_SERVICE)
    except Exception:  # noqa: BLE001
        logger.warning("Could not record a metric", extra={"metric": name}, exc_info=True)
