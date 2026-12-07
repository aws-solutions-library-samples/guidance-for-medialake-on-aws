"""Tests for shared_utilities.observability module.

Covers emit_business_metric, emit_count, emit_latency, timed context
manager, add_trace_annotation, and add_trace_metadata.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest
from shared_utilities.observability import (
    add_trace_annotation,
    add_trace_metadata,
    emit_business_metric,
    emit_count,
    emit_latency,
    timed,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Tests: emit_business_metric
# ---------------------------------------------------------------------------


class TestEmitBusinessMetric:
    """Test emit_business_metric function."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_emits_metric_with_name_and_value(self) -> None:
        """Calls metrics.add_metric with correct name, unit, and value."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        emit_business_metric(metrics, "AssetCreated", value=1)
        metrics.add_metric.assert_called_once_with(
            name="AssetCreated", unit=MetricUnit.Count, value=1
        )

    def test_default_value_is_one(self) -> None:
        """Default metric value is 1."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        emit_business_metric(metrics, "AssetCreated")
        metrics.add_metric.assert_called_once_with(
            name="AssetCreated", unit=MetricUnit.Count, value=1
        )

    def test_custom_unit(self) -> None:
        """Custom MetricUnit is passed through."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        emit_business_metric(metrics, "UploadSize", value=1024, unit=MetricUnit.Bytes)
        metrics.add_metric.assert_called_once_with(
            name="UploadSize", unit=MetricUnit.Bytes, value=1024
        )

    def test_adds_tenant_dimension_from_context(self) -> None:
        """Adds TenantId dimension when available in request context."""
        metrics = MagicMock()
        set_request_context(RequestContext(tenant_id="tenant-abc", environment="dev"))
        emit_business_metric(metrics, "TestMetric")

        dimension_calls = metrics.add_dimension.call_args_list
        tenant_call = [c for c in dimension_calls if c[1].get("name") == "TenantId"]
        assert len(tenant_call) == 1
        assert tenant_call[0][1]["value"] == "tenant-abc"

    def test_adds_environment_dimension_from_context(self) -> None:
        """Adds Environment dimension when available in request context."""
        metrics = MagicMock()
        set_request_context(RequestContext(tenant_id="t1", environment="prod"))
        emit_business_metric(metrics, "TestMetric")

        dimension_calls = metrics.add_dimension.call_args_list
        env_call = [c for c in dimension_calls if c[1].get("name") == "Environment"]
        assert len(env_call) == 1
        assert env_call[0][1]["value"] == "prod"

    def test_no_dimensions_without_context(self) -> None:
        """No tenant/environment dimensions when context is empty."""
        metrics = MagicMock()
        emit_business_metric(metrics, "TestMetric")
        # No add_dimension calls for tenant/env (empty strings are falsy)
        for c in metrics.add_dimension.call_args_list:
            assert c[1].get("name") not in ("TenantId", "Environment")

    def test_custom_dimensions_added(self) -> None:
        """Custom dimensions are added alongside standard ones."""
        metrics = MagicMock()
        emit_business_metric(
            metrics,
            "CustomMetric",
            dimensions={"Service": "assets", "Operation": "create"},
        )
        dimension_calls = metrics.add_dimension.call_args_list
        dim_names = [c[1]["name"] for c in dimension_calls]
        assert "Service" in dim_names
        assert "Operation" in dim_names


# ---------------------------------------------------------------------------
# Tests: emit_count
# ---------------------------------------------------------------------------


class TestEmitCount:
    """Test emit_count convenience function."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_emits_count_metric(self) -> None:
        """emit_count calls add_metric with Count unit."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        emit_count(metrics, "ItemsProcessed", value=5)
        metrics.add_metric.assert_called_once_with(
            name="ItemsProcessed", unit=MetricUnit.Count, value=5
        )

    def test_default_value_one(self) -> None:
        """Default count value is 1."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        emit_count(metrics, "ItemCreated")
        metrics.add_metric.assert_called_once_with(
            name="ItemCreated", unit=MetricUnit.Count, value=1
        )


# ---------------------------------------------------------------------------
# Tests: emit_latency
# ---------------------------------------------------------------------------


class TestEmitLatency:
    """Test emit_latency function."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_emits_latency_metric(self) -> None:
        """emit_latency emits a Milliseconds metric."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        start = time.perf_counter() - 0.1  # 100ms ago
        elapsed = emit_latency(metrics, "QueryDuration", start)
        assert elapsed >= 100  # At least 100ms
        metrics.add_metric.assert_called_once()
        call_kwargs = metrics.add_metric.call_args[1]
        assert call_kwargs["name"] == "QueryDuration"
        assert call_kwargs["unit"] == MetricUnit.Milliseconds

    def test_returns_elapsed_ms(self) -> None:
        """Returns elapsed time in milliseconds."""
        metrics = MagicMock()
        start = time.perf_counter()
        time.sleep(0.01)  # Sleep 10ms
        elapsed = emit_latency(metrics, "Duration", start)
        assert elapsed >= 5  # Allow some tolerance


# ---------------------------------------------------------------------------
# Tests: timed context manager
# ---------------------------------------------------------------------------


class TestTimed:
    """Test timed context manager."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_emits_duration_metric(self) -> None:
        """timed emits a Milliseconds metric after the block completes."""
        from aws_lambda_powertools.metrics import MetricUnit

        metrics = MagicMock()
        with timed(metrics, "TestOperation"):
            time.sleep(0.01)  # 10ms of work

        metrics.add_metric.assert_called_once()
        call_kwargs = metrics.add_metric.call_args[1]
        assert call_kwargs["name"] == "TestOperation"
        assert call_kwargs["unit"] == MetricUnit.Milliseconds
        assert call_kwargs["value"] >= 5  # Allow tolerance

    def test_emits_metric_on_exception(self) -> None:
        """timed emits metric even when block raises."""

        metrics = MagicMock()
        with pytest.raises(ValueError):
            with timed(metrics, "FailOp"):
                raise ValueError("boom")

        metrics.add_metric.assert_called_once()

    def test_with_tracer_adds_metadata(self) -> None:
        """timed adds X-Ray metadata when tracer is provided."""
        metrics = MagicMock()
        tracer = MagicMock()
        # Mock subsegment existence
        tracer.provider.current_subsegment.return_value = MagicMock()

        with timed(metrics, "TracedOp", tracer=tracer):
            pass

        # Check tracer.put_metadata was called for duration
        metadata_calls = tracer.put_metadata.call_args_list
        duration_calls = [c for c in metadata_calls if "duration_ms" in str(c)]
        assert len(duration_calls) > 0

    def test_without_tracer(self) -> None:
        """timed works correctly without tracer."""
        metrics = MagicMock()
        with timed(metrics, "NoTracerOp"):
            pass

        metrics.add_metric.assert_called_once()


# ---------------------------------------------------------------------------
# Tests: add_trace_annotation / add_trace_metadata
# ---------------------------------------------------------------------------


class TestTraceHelpers:
    """Test X-Ray trace annotation and metadata helpers."""

    def test_add_trace_annotation(self) -> None:
        """add_trace_annotation calls tracer.put_annotation."""
        tracer = MagicMock()
        add_trace_annotation(tracer, "tenant_id", "tenant-abc")
        tracer.put_annotation.assert_called_once_with(key="tenant_id", value="tenant-abc")

    def test_add_trace_annotation_int(self) -> None:
        """add_trace_annotation supports int values."""
        tracer = MagicMock()
        add_trace_annotation(tracer, "item_count", 42)
        tracer.put_annotation.assert_called_once_with(key="item_count", value=42)

    def test_add_trace_annotation_bool(self) -> None:
        """add_trace_annotation supports bool values."""
        tracer = MagicMock()
        add_trace_annotation(tracer, "is_admin", True)
        tracer.put_annotation.assert_called_once_with(key="is_admin", value=True)

    def test_add_trace_metadata(self) -> None:
        """add_trace_metadata calls tracer.put_metadata."""
        tracer = MagicMock()
        add_trace_metadata(tracer, "request_body", {"key": "value"})
        tracer.put_metadata.assert_called_once_with(key="request_body", value={"key": "value"})

    def test_add_trace_metadata_complex(self) -> None:
        """add_trace_metadata handles complex JSON-serializable values."""
        tracer = MagicMock()
        complex_value = {"items": [1, 2, 3], "nested": {"a": "b"}}
        add_trace_metadata(tracer, "complex", complex_value)
        tracer.put_metadata.assert_called_once_with(key="complex", value=complex_value)
