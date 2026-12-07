"""Tests for GraphSyncWorker observability — metrics and slow query logging.

Covers:
- ``ProcessingDuration`` metric is emitted for each processed record
- Slow Neptune query warning logged when a graph query exceeds the
  traversal threshold of 200ms
- Fast queries do not produce a slow-query warning
- ``ProcessingDuration`` is emitted even when a record fails
"""

import json
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")


def _make_sqs_event(records: list[dict]) -> dict:
    """Build an SQS event wrapping EventBridge event envelopes."""
    sqs_records = []
    for i, body in enumerate(records):
        sqs_records.append(
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(body) if isinstance(body, dict) else body,
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
        )
    return {"Records": sqs_records}


def _make_event_envelope(detail_type: str, detail: dict) -> dict:
    """Build an EventBridge event envelope."""
    return {
        "id": "evt-12345",
        "source": "media-lake.entities",
        "detail-type": detail_type,
        "detail": detail,
        "time": "2024-01-01T00:00:00Z",
    }


_TENANT_ID = "tenant-abc"


class TestProcessingDurationMetric:
    """ProcessingDuration is emitted for processed records."""

    @patch("workers.graph_sync.handler._handle_entity_created")
    @patch("workers.graph_sync.handler.metrics")
    def test_processing_duration_metric_emitted_on_success(
        self, mock_metrics, mock_handler, lambda_context
    ):
        from aws_lambda_powertools.metrics import MetricUnit
        from workers.graph_sync.handler import handler

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-1", "name": "Test"}
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []

        metric_calls = mock_metrics.add_metric.call_args_list
        duration_calls = [c for c in metric_calls if c.kwargs.get("name") == "ProcessingDuration"]
        assert len(duration_calls) == 1, (
            "Expected exactly one ProcessingDuration metric for a single record"
        )
        call = duration_calls[0]
        assert call.kwargs["unit"] == MetricUnit.Milliseconds
        # Duration should be a non-negative number
        assert call.kwargs["value"] >= 0

    @patch("workers.graph_sync.handler._handle_entity_created")
    @patch("workers.graph_sync.handler.metrics")
    def test_processing_duration_metric_emitted_on_failure(
        self, mock_metrics, mock_handler, lambda_context
    ):
        """ProcessingDuration is emitted even if the record fails to process."""
        from workers.graph_sync.handler import handler

        mock_handler.side_effect = Exception("Neptune error")

        detail = {"tenant_id": _TENANT_ID, "entity_id": "ent-1"}
        event = _make_sqs_event([_make_event_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1

        metric_calls = mock_metrics.add_metric.call_args_list
        duration_calls = [c for c in metric_calls if c.kwargs.get("name") == "ProcessingDuration"]
        assert len(duration_calls) == 1, (
            "ProcessingDuration must be emitted even on processing failure"
        )

    @patch("workers.graph_sync.handler._handle_entity_created")
    @patch("workers.graph_sync.handler._handle_asset_created")
    @patch("workers.graph_sync.handler.metrics")
    def test_processing_duration_emitted_per_record_in_batch(
        self,
        mock_metrics,
        mock_asset_handler,
        mock_entity_handler,
        lambda_context,
    ):
        """Each record in the batch produces its own ProcessingDuration metric."""
        from workers.graph_sync.handler import handler

        event = _make_sqs_event(
            [
                _make_event_envelope("EntityCreated", {"tenant_id": _TENANT_ID, "entity_id": "e1"}),
                _make_event_envelope("AssetCreated", {"tenant_id": _TENANT_ID, "asset_id": "a1"}),
                _make_event_envelope("EntityCreated", {"tenant_id": _TENANT_ID, "entity_id": "e2"}),
            ]
        )

        handler(event, lambda_context)

        duration_calls = [
            c
            for c in mock_metrics.add_metric.call_args_list
            if c.kwargs.get("name") == "ProcessingDuration"
        ]
        assert len(duration_calls) == 3


class TestSlowQueryLogging:
    """Slow graph queries are logged with duration."""

    @patch("workers.graph_sync.handler.asyncio.run")
    @patch("workers.graph_sync.handler.time.perf_counter_ns")
    @patch("workers.graph_sync.handler._get_neptune_client")
    @patch("workers.graph_sync.handler.logger")
    def test_warning_logged_when_query_exceeds_traversal_threshold(
        self,
        mock_logger,
        mock_get_client,
        mock_perf_counter_ns,
        mock_asyncio_run,
    ):
        """A warning is logged when a Neptune query exceeds 200ms."""
        from workers.graph_sync.handler import _run_query

        # Simulate: start at 0ns, end at 250_000_000ns (250ms — exceeds 200ms)
        mock_perf_counter_ns.side_effect = [0, 250_000_000]

        mock_asyncio_run.return_value = {"results": []}

        _run_query("MERGE (n:Entity {id: 'e-1'})", "tenant-x")

        # Find the slow-query warning call
        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "Slow Neptune query" in c.args[0]
        ]
        assert len(warning_calls) == 1, "Expected slow query warning"
        extra = warning_calls[0].kwargs.get("extra", {})
        assert extra["duration_ms"] == 250.0
        assert extra["threshold_ms"] == 200
        assert extra["tenant_id"] == "tenant-x"
        assert "query_preview" in extra

    @patch("workers.graph_sync.handler.asyncio.run")
    @patch("workers.graph_sync.handler.time.perf_counter_ns")
    @patch("workers.graph_sync.handler._get_neptune_client")
    @patch("workers.graph_sync.handler.logger")
    def test_no_warning_logged_when_query_under_threshold(
        self,
        mock_logger,
        mock_get_client,
        mock_perf_counter_ns,
        mock_asyncio_run,
    ):
        """Fast queries do not produce a slow-query warning."""
        from workers.graph_sync.handler import _run_query

        # Simulate: start 0, end 50_000_000ns (50ms — well under 200ms)
        mock_perf_counter_ns.side_effect = [0, 50_000_000]

        mock_asyncio_run.return_value = {"results": []}

        _run_query("MERGE (n:Entity {id: 'e-1'})", "tenant-x")

        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "Slow Neptune query" in c.args[0]
        ]
        assert warning_calls == []

    @patch("workers.graph_sync.handler.asyncio.run")
    @patch("workers.graph_sync.handler.time.perf_counter_ns")
    @patch("workers.graph_sync.handler._get_neptune_client")
    @patch("workers.graph_sync.handler.logger")
    def test_warning_logged_using_ann_threshold_when_specified(
        self,
        mock_logger,
        mock_get_client,
        mock_perf_counter_ns,
        mock_asyncio_run,
    ):
        """When the ANN threshold is passed, 250ms is fast (no warning)."""
        from workers.graph_sync.handler import SLOW_QUERY_ANN_MS, _run_query

        # 250ms is below the 300ms ANN threshold
        mock_perf_counter_ns.side_effect = [0, 250_000_000]

        mock_asyncio_run.return_value = {"results": []}

        _run_query(
            "CALL neptune.algo.vectors.topKByEmbedding(...)",
            "tenant-x",
            threshold_ms=SLOW_QUERY_ANN_MS,
        )

        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "Slow Neptune query" in c.args[0]
        ]
        assert warning_calls == [], (
            "250ms ANN query should not trigger a warning at the 300ms threshold"
        )

    @patch("workers.graph_sync.handler.asyncio.run")
    @patch("workers.graph_sync.handler.time.perf_counter_ns")
    @patch("workers.graph_sync.handler._get_neptune_client")
    @patch("workers.graph_sync.handler.logger")
    def test_warning_logged_when_query_at_threshold_boundary_exceeded(
        self,
        mock_logger,
        mock_get_client,
        mock_perf_counter_ns,
        mock_asyncio_run,
    ):
        """201ms query crosses the 200ms traversal threshold and triggers a warning."""
        from workers.graph_sync.handler import _run_query

        mock_perf_counter_ns.side_effect = [0, 201_000_000]
        mock_asyncio_run.return_value = {"results": []}

        _run_query("MERGE (n:Entity {id: 'e-1'})", "tenant-x")

        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "Slow Neptune query" in c.args[0]
        ]
        assert len(warning_calls) == 1
