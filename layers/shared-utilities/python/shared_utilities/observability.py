"""Observability utilities for Media Lake Lambda functions.

Provides convenience wrappers around Powertools Metrics and X-Ray
that automatically include tenant_id and environment as dimensions.

Usage:
    from shared_utilities.observability import emit_count, emit_latency, timed

    emit_count("AssetCreated")
    emit_latency("DynamoDBQuery", start_time)

    with timed("ExternalApiCall"):
        response = client.call()
"""

import time
from contextlib import contextmanager
from typing import Any

from aws_lambda_powertools import Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit


def emit_business_metric(
    metrics: Metrics,
    name: str,
    value: float = 1,
    unit: MetricUnit = MetricUnit.Count,
    dimensions: dict[str, str] | None = None,
) -> None:
    """Emit a business metric with standard dimensions.

    Automatically includes tenant_id and environment from request context
    if available.

    Args:
        metrics: Powertools Metrics instance.
        name: Metric name.
        value: Metric value.
        unit: Metric unit (default Count).
        dimensions: Additional dimensions to include.
    """
    from shared_utilities.request_context import get_request_context

    ctx = get_request_context()

    if ctx.tenant_id:
        metrics.add_dimension(name="TenantId", value=ctx.tenant_id)
    if ctx.environment:
        metrics.add_dimension(name="Environment", value=ctx.environment)

    if dimensions:
        for dim_name, dim_value in dimensions.items():
            metrics.add_dimension(name=dim_name, value=dim_value)

    metrics.add_metric(name=name, unit=unit, value=value)


def emit_count(metrics: Metrics, name: str, value: int = 1) -> None:
    """Shorthand for emitting a Count metric.

    Args:
        metrics: Powertools Metrics instance.
        name: Metric name.
        value: Count value (default 1).
    """
    emit_business_metric(metrics, name, value=value, unit=MetricUnit.Count)


def emit_latency(metrics: Metrics, name: str, start_time: float) -> float:
    """Emit a latency metric from a perf_counter start time.

    Args:
        metrics: Powertools Metrics instance.
        name: Metric name.
        start_time: Value from time.perf_counter().

    Returns:
        Elapsed milliseconds.
    """
    elapsed_ms = (time.perf_counter() - start_time) * 1000
    emit_business_metric(metrics, name, value=elapsed_ms, unit=MetricUnit.Milliseconds)
    return elapsed_ms


@contextmanager
def timed(
    metrics: Metrics,
    metric_name: str,
    tracer: Tracer | None = None,
):
    """Context manager that auto-emits duration as a metric.

    Optionally adds an X-Ray subsegment for the timed operation.

    Usage:
        with timed(metrics, "DynamoDBQuery", tracer=tracer):
            result = table.query(...)

    Args:
        metrics: Powertools Metrics instance.
        metric_name: Name for the duration metric.
        tracer: Optional Tracer for X-Ray subsegment.
    """
    start = time.perf_counter()

    if tracer:
        subsegment = tracer.provider.current_subsegment()
        if subsegment:
            tracer.put_metadata(f"{metric_name}_start", time.time())

    try:
        yield
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000
        emit_business_metric(metrics, metric_name, value=elapsed_ms, unit=MetricUnit.Milliseconds)

        if tracer:
            tracer.put_metadata(f"{metric_name}_duration_ms", elapsed_ms)


def add_trace_annotation(tracer: Tracer, key: str, value: str | int | bool) -> None:
    """Add an X-Ray annotation (indexed, searchable in traces).

    Args:
        tracer: Powertools Tracer instance.
        key: Annotation key.
        value: Annotation value (must be string, int, or bool).
    """
    tracer.put_annotation(key=key, value=value)


def add_trace_metadata(tracer: Tracer, key: str, value: Any) -> None:
    """Add X-Ray metadata (not indexed, for larger payloads).

    Args:
        tracer: Powertools Tracer instance.
        key: Metadata key.
        value: Any JSON-serializable value.
    """
    tracer.put_metadata(key=key, value=value)
