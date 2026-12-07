"""GET /pipelines/metrics — Aggregated operational metrics.

Returns stub metrics for pipeline fleet health.

"""

from __future__ import annotations

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
tracer = Tracer()


def register_metrics_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/metrics route."""

    @app.get("/pipelines/metrics")
    @tracer.capture_method
    def get_metrics():
        """Return aggregated pipeline metrics."""
        ctx = get_current_context()

        return json_response(
            data={
                "tenant_id": ctx.tenant_id,
                "total_pipelines": 0,
                "active_pipelines": 0,
                "total_executions_24h": 0,
                "failed_executions_24h": 0,
                "success_rate_24h": 100.0,
                "avg_duration_seconds": 0,
                "dlq_depth": 0,
            }
        )
