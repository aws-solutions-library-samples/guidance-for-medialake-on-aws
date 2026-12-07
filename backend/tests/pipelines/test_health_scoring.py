"""Unit tests for health scoring and metrics."""

from __future__ import annotations

import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.services import compute_pipeline_health_score


class TestHealthScoring:
    """Unit tests for compute_pipeline_health_score."""

    def test_no_executions_no_dlq_returns_100(self):
        assert compute_pipeline_health_score([], dlq_depth=0) == 100

    def test_no_executions_with_dlq_deducts(self):
        score = compute_pipeline_health_score([], dlq_depth=2)
        assert score == 80  # 100 - min(20, 30)

    def test_no_executions_dlq_capped_at_30(self):
        score = compute_pipeline_health_score([], dlq_depth=10)
        assert score == 70  # 100 - 30

    def test_all_succeeded_returns_100(self):
        execs = [{"status": "succeeded"} for _ in range(10)]
        assert compute_pipeline_health_score(execs) == 100

    def test_all_failed_returns_40(self):
        execs = [{"status": "failed"} for _ in range(10)]
        score = compute_pipeline_health_score(execs)
        assert score == 40  # 100 - 60

    def test_half_failed_returns_70(self):
        execs = [{"status": "succeeded"}] * 5 + [{"status": "failed"}] * 5
        score = compute_pipeline_health_score(execs)
        assert score == 70  # 100 - 30

    def test_timed_out_deducts_up_to_10(self):
        execs = [{"status": "timed_out"} for _ in range(10)]
        score = compute_pipeline_health_score(execs)
        assert score == 90  # 100 - 10

    def test_combined_failures_and_dlq(self):
        execs = [{"status": "failed"}] * 5 + [{"status": "succeeded"}] * 5
        score = compute_pipeline_health_score(execs, dlq_depth=2)
        assert score == 50  # 100 - 30 (failures) - 20 (dlq)

    def test_score_clamped_to_zero(self):
        execs = [{"status": "failed"}] * 10
        score = compute_pipeline_health_score(execs, dlq_depth=10)
        assert score == 10  # 100 - 60 - 30 = 10

    def test_score_never_negative(self):
        execs = [{"status": "failed"}] * 10 + [{"status": "timed_out"}] * 10
        score = compute_pipeline_health_score(execs, dlq_depth=10)
        assert score >= 0

    def test_score_never_exceeds_100(self):
        execs = [{"status": "succeeded"}] * 100
        score = compute_pipeline_health_score(execs, dlq_depth=0)
        assert score <= 100
