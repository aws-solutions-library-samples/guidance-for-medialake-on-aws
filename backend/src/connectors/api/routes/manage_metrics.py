"""Connector metrics routes (SQS + Lambda CloudWatch time-series).

A connector is served only the series that apply to it — queue series only when it has a
queue — each flagged ``overview`` when its Overview chart plots it
(:meth:`MetricsGateway.applicable_series`).

Exposes per-connector and aggregate (tenant-wide) time-series for the connector
monitoring UI. Reads AWS-native CloudWatch metrics via :class:`MetricsGateway`.

  - ``GET /connectors/metrics/summary``      aggregate + per-connector breakdown
  - ``GET /connectors/<connector_id>/metrics`` single-connector series

The aggregate path is intentionally 3-segment (``/connectors/metrics/summary``,
mirroring ``/connectors/dlq/status``) so it is never shadowed by the dynamic
``/connectors/<connector_id>`` route under Powertools' registration-order matching.

**Implements:, (read path)**
"""

from __future__ import annotations

from aws_lambda_powertools.metrics import MetricUnit
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

from handler import app, declaration_for, metrics, repository, tracer
from metrics_gateway import DEFAULT_WINDOW, WINDOW_SECONDS, MetricsGateway
from models import AggregateMetricsResponse, ConnectorMetricsResponse

_gateway = MetricsGateway()


def _parse_window() -> str:
    """Read and validate the ``?window=`` query param, defaulting to 24h."""
    value = app.current_event.get_query_string_value("window", DEFAULT_WINDOW)
    return value if value in WINDOW_SECONDS else DEFAULT_WINDOW


def _parse_period() -> int | None:
    """Read an optional positive integer ``?period=`` (seconds) override."""
    raw = app.current_event.get_query_string_value("period", "")
    if not raw:
        return None
    try:
        period = int(raw)
    except ValueError:
        return None
    return period if period > 0 else None


@app.get("/connectors/metrics/summary")
@tracer.capture_method
def get_aggregate_metrics():
    """Aggregate metrics across all of the tenant's connectors.

    Returns the tenant-wide aggregate series plus a per-connector breakdown in a
    single response, so the monitoring dashboard and every per-connector sparkline
    hydrate from one call.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetConnectorAggregateMetrics", unit=MetricUnit.Count, value=1)

    window = _parse_window()
    period = _parse_period()

    connectors, _ = repository.list_connectors(tenant_id=tenant_id, limit=100)
    active = [c for c in connectors if c.get("status") not in ("deleted",)]

    capabilities = {c.get("connector_id", ""): declaration_for(c).capabilities for c in active}
    result = _gateway.get_aggregate_metrics(
        active, window=window, period=period, capabilities=capabilities
    )
    return json_response(data=AggregateMetricsResponse(**result).model_dump(mode="json"))


@app.get("/connectors/<connector_id>/metrics")
@tracer.capture_method
def get_connector_metrics(connector_id: str):
    """Time-series metrics for a single connector (read path)."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetConnectorMetrics", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    window = _parse_window()
    period = _parse_period()

    result = _gateway.get_connector_metrics(
        item, window=window, period=period, capabilities=declaration_for(item).capabilities
    )
    return json_response(data=ConnectorMetricsResponse(**result).model_dump(mode="json"))
