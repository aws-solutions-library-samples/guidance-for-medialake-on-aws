"""Tests for self-observability metrics helpers."""

from __future__ import annotations

from infra.observability import (
    compute_indexer_lag_seconds,
    emit_metric,
    stream_record_creation_millis,
)


class TestIndexerLag:
    def test_lag_is_now_minus_creation(self):
        # created at 1000s, now at 1005s → 5s lag
        lag = compute_indexer_lag_seconds(1_000_000.0, 1_005_000.0)
        assert lag == 5.0

    def test_missing_creation_returns_none(self):
        assert compute_indexer_lag_seconds(None, 1_005_000.0) is None
        assert compute_indexer_lag_seconds(0, 1_005_000.0) is None

    def test_clock_skew_clamped_to_zero(self):
        # creation slightly after "now" (skew) → clamp to 0, never negative
        assert compute_indexer_lag_seconds(1_005_000.0, 1_000_000.0) == 0.0


class TestStreamCreationMillis:
    def test_epoch_seconds_normalized_to_millis(self):
        record = {"dynamodb": {"ApproximateCreationDateTime": 1700.0}}
        assert stream_record_creation_millis(record) == 1_700_000.0

    def test_absent_returns_none(self):
        assert stream_record_creation_millis({"dynamodb": {}}) is None


class TestEmitMetric:
    def test_emit_delegates_to_metrics(self):
        calls = []

        class _M:
            def add_metric(self, name, unit, value):
                calls.append((name, value))

        emit_metric(_M(), "IndexSuccess")
        assert calls and calls[0][0] == "IndexSuccess"

    def test_emit_never_raises_on_backend_error(self):
        class _Boom:
            def add_metric(self, **_):
                raise RuntimeError("cloudwatch down")

        # Must swallow — metrics must never break the data path.
        emit_metric(_Boom(), "IndexSuccess")
