"""Tests for observability module — emit_business_metric, emit_count, emit_latency, timed."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools import Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from shared_utilities.observability import (
    add_trace_annotation,
    add_trace_metadata,
    emit_business_metric,
    emit_count,
    emit_latency,
    timed,
)


@pytest.fixture()
def mock_metrics():
    """Create a mock Metrics instance."""
    return MagicMock(spec=Metrics)


@pytest.fixture()
def mock_tracer():
    """Create a mock Tracer instance."""
    return MagicMock(spec=Tracer)


def _mock_request_context(tenant_id="", environment=""):
    """Create a mock RequestContext."""
    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.environment = environment
    return ctx


class TestEmitBusinessMetric:
    """Test emit_business_metric with context injection."""

    @patch("shared_utilities.request_context.get_request_context")
    def test_emits_metric(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context(tenant_id="t-1", environment="dev")
        emit_business_metric(mock_metrics, "TestMetric", value=5)
        mock_metrics.add_metric.assert_called_once_with(
            name="TestMetric", unit=MetricUnit.Count, value=5
        )

    @patch("shared_utilities.request_context.get_request_context")
    def test_adds_tenant_dimension(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context(tenant_id="t-1", environment="dev")
        emit_business_metric(mock_metrics, "M")
        dims = {
            c.kwargs["name"]: c.kwargs["value"] for c in mock_metrics.add_dimension.call_args_list
        }
        assert dims == {"TenantId": "t-1", "Environment": "dev"}

    @patch("shared_utilities.request_context.get_request_context")
    def test_adds_no_dimension_for_an_empty_context(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        emit_business_metric(mock_metrics, "M")
        mock_metrics.add_dimension.assert_not_called()

    @patch("shared_utilities.request_context.get_request_context")
    def test_adds_custom_dimensions(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        emit_business_metric(mock_metrics, "M", dimensions={"Region": "us-east-1"})
        mock_metrics.add_dimension.assert_called_once_with(name="Region", value="us-east-1")


class TestEmitCount:
    """Test emit_count shorthand."""

    @patch("shared_utilities.request_context.get_request_context")
    def test_emits_count(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        emit_count(mock_metrics, "ItemCreated", value=3)
        mock_metrics.add_metric.assert_called_once_with(
            name="ItemCreated", unit=MetricUnit.Count, value=3
        )


class TestEmitLatency:
    """Test emit_latency from perf_counter."""

    @patch("shared_utilities.request_context.get_request_context")
    def test_returns_elapsed(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        start = time.perf_counter() - 0.1  # 100ms ago
        elapsed = emit_latency(mock_metrics, "QueryTime", start)
        assert elapsed >= 100
        kwargs = mock_metrics.add_metric.call_args.kwargs
        assert kwargs["name"] == "QueryTime"
        assert kwargs["unit"] == MetricUnit.Milliseconds
        assert kwargs["value"] == elapsed


class TestTimed:
    """Test timed context manager."""

    @patch("shared_utilities.request_context.get_request_context")
    def test_emits_duration(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        with timed(mock_metrics, "OpDuration"):
            time.sleep(0.01)
        mock_metrics.add_metric.assert_called_once()
        kwargs = mock_metrics.add_metric.call_args.kwargs
        assert kwargs["name"] == "OpDuration"
        assert kwargs["unit"] == MetricUnit.Milliseconds
        assert kwargs["value"] >= 10

    @patch("shared_utilities.request_context.get_request_context")
    def test_emits_duration_when_the_body_raises(self, mock_get_ctx, mock_metrics):
        mock_get_ctx.return_value = _mock_request_context()
        with pytest.raises(RuntimeError), timed(mock_metrics, "OpDuration"):
            raise RuntimeError("boom")
        assert mock_metrics.add_metric.call_args.kwargs["name"] == "OpDuration"


class TestTraceHelpers:
    """Test X-Ray annotation and metadata helpers."""

    def test_add_annotation(self, mock_tracer):
        add_trace_annotation(mock_tracer, "userId", "u-1")
        mock_tracer.put_annotation.assert_called_once_with(key="userId", value="u-1")

    def test_add_metadata(self, mock_tracer):
        add_trace_metadata(mock_tracer, "payload", {"key": "val"})
        mock_tracer.put_metadata.assert_called_once_with(key="payload", value={"key": "val"})
