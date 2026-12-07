"""Compute metering must follow the runtime, not default to Lambda.

Before this existed, an ecs_fargate step reported NO compute meters at all:
``_memory_limit_mb()`` found no ``AWS_LAMBDA_FUNCTION_MEMORY_SIZE`` and the
Lambda meter suppressed itself rather than guess. Verified live — the succeeded
19-minute stem-extraction step carried no ``metered_units`` at all, i.e. the
single most expensive tier in the platform looked free.

The fix is NOT to set the Lambda memory var for Fargate: that would price
Fargate consumption against the Lambda price book, which is confidently wrong
rather than honestly absent.
"""

from __future__ import annotations

import pytest
from medialake_node_core.metering import (
    FARGATE_GB_SECOND,
    FARGATE_SERVICE,
    FARGATE_VCPU_SECOND,
    LAMBDA_SERVICE,
    fargate_compute_meters,
)
from node_middleware.decorator import _compute_meters, _fargate_sizing


class TestFargateComputeMeters:
    def test_vcpu_and_memory_are_metered_separately(self):
        """Fargate prices the two dimensions independently, unlike Lambda."""
        meters = fargate_compute_meters(duration_ms=60_000, vcpu=2.0, memory_mb=4096)
        by_unit = {m.unit: m for m in meters}
        assert set(by_unit) == {FARGATE_VCPU_SECOND, FARGATE_GB_SECOND}
        # 2 vCPU for 60s
        assert by_unit[FARGATE_VCPU_SECOND].quantity == pytest.approx(120.0)
        # 4 GiB for 60s
        assert by_unit[FARGATE_GB_SECOND].quantity == pytest.approx(240.0)

    def test_service_token_is_not_lambda(self):
        """Pricing keys on the service token; the wrong one prices wrongly."""
        for meter in fargate_compute_meters(1000, 1.0, 2048):
            assert meter.service == FARGATE_SERVICE
            assert meter.service != LAMBDA_SERVICE

    def test_there_is_no_per_request_charge(self):
        """A task is not an invocation; Fargate has no request unit."""
        units = {m.unit for m in fargate_compute_meters(1000, 1.0, 2048)}
        assert "request" not in units

    def test_measured_provenance_is_declared(self):
        """Handler wall time excludes task start / image pull, so it is low."""
        for meter in fargate_compute_meters(1000, 1.0, 2048):
            assert meter.source == "measured"

    @pytest.mark.parametrize(
        ("duration_ms", "vcpu", "memory_mb"),
        [(0, 1.0, 1024), (-5, 1.0, 1024), (1000, 0, 1024), (1000, 1.0, 0)],
    )
    def test_unknown_sizing_reports_nothing_rather_than_zero(
        self, duration_ms: float, vcpu: float, memory_mb: int
    ):
        """Unattributed is honest; zero would claim the step was free."""
        assert fargate_compute_meters(duration_ms, vcpu, memory_mb) == []


class TestTierSelection:
    def test_fargate_sizing_read_from_task_definition_env(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("NODE_FARGATE_VCPU", "2.0")
        monkeypatch.setenv("NODE_FARGATE_MEMORY_MB", "4096")
        assert _fargate_sizing() == (2.0, 4096)

    @pytest.mark.parametrize(
        ("vcpu", "memory"), [("", ""), ("not-a-number", "4096"), ("2.0", "abc")]
    )
    def test_partial_or_unparseable_sizing_never_meters_fargate(
        self, monkeypatch: pytest.MonkeyPatch, vcpu: str, memory: str
    ):
        """Both dimensions are required to price a task.

        Half a sizing cannot produce a correct cost, so the tier is not claimed
        — ``_compute_meters`` falls through to the Lambda meter, which on a
        container (no Lambda memory var) yields nothing at all rather than a
        number derived from a missing dimension.
        """
        monkeypatch.setenv("NODE_FARGATE_VCPU", vcpu)
        monkeypatch.setenv("NODE_FARGATE_MEMORY_MB", memory)
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", raising=False)
        vcpu_value, memory_value = _fargate_sizing()
        assert vcpu_value == 0.0 or memory_value == 0
        assert _compute_meters(10_000) == []

    def test_container_runtime_emits_fargate_meters(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", raising=False)
        monkeypatch.setenv("NODE_FARGATE_VCPU", "1.0")
        monkeypatch.setenv("NODE_FARGATE_MEMORY_MB", "2048")
        services = {m.service for m in _compute_meters(10_000)}
        assert services == {FARGATE_SERVICE}

    def test_lambda_runtime_still_emits_lambda_meters(self, monkeypatch: pytest.MonkeyPatch):
        """The existing tier must be untouched by the new branch."""
        monkeypatch.delenv("NODE_FARGATE_VCPU", raising=False)
        monkeypatch.delenv("NODE_FARGATE_MEMORY_MB", raising=False)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")
        services = {m.service for m in _compute_meters(10_000)}
        assert services == {LAMBDA_SERVICE}

    def test_fargate_sizing_wins_when_both_are_somehow_present(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Explicit Fargate sizing is the stronger signal about the runtime."""
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")
        monkeypatch.setenv("NODE_FARGATE_VCPU", "1.0")
        monkeypatch.setenv("NODE_FARGATE_MEMORY_MB", "2048")
        services = {m.service for m in _compute_meters(10_000)}
        assert services == {FARGATE_SERVICE}

    def test_neither_configured_reports_nothing(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("NODE_FARGATE_VCPU", raising=False)
        monkeypatch.delenv("NODE_FARGATE_MEMORY_MB", raising=False)
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", raising=False)
        assert _compute_meters(10_000) == []


# ---------------------------------------------------------------------------
# AWS Batch (EC2 GPU) tier
# ---------------------------------------------------------------------------

from medialake_node_core.metering import (  # noqa: E402
    BATCH_GB_SECOND,
    BATCH_GPU_SECOND,
    BATCH_SERVICE,
    BATCH_VCPU_SECOND,
    batch_compute_meters,
)


class TestBatchComputeMeters:
    def test_three_dimensions_under_a_distinct_service(self):
        meters = batch_compute_meters(duration_ms=60_000, vcpu=4.0, memory_mb=8192, gpus=1)
        by_unit = {m.unit: m for m in meters}
        assert set(by_unit) == {BATCH_VCPU_SECOND, BATCH_GB_SECOND, BATCH_GPU_SECOND}
        assert by_unit[BATCH_VCPU_SECOND].quantity == pytest.approx(240.0)
        assert by_unit[BATCH_GB_SECOND].quantity == pytest.approx(480.0)
        assert by_unit[BATCH_GPU_SECOND].quantity == pytest.approx(60.0)
        for m in meters:
            assert m.service == BATCH_SERVICE
            assert m.service not in (FARGATE_SERVICE, LAMBDA_SERVICE)
            assert m.source == "measured"

    @pytest.mark.parametrize(
        ("d", "v", "m", "g"),
        [(0, 1.0, 1024, 1), (1000, 0, 1024, 1), (1000, 1.0, 0, 1), (1000, 1.0, 1024, 0)],
    )
    def test_unknown_sizing_is_unmetered_not_guessed(self, d, v, m, g):
        assert batch_compute_meters(d, v, m, g) == []

    def test_compute_tier_env_routes_to_the_batch_meter(self, monkeypatch):
        """A Batch job definition injects NODE_COMPUTE_TIER + its own sizing;
        the Fargate variables are absent, and must NOT be consulted."""
        monkeypatch.setenv("NODE_COMPUTE_TIER", "aws_batch")
        monkeypatch.setenv("NODE_BATCH_VCPU", "5")
        monkeypatch.setenv("NODE_BATCH_MEMORY_MB", "10240")
        monkeypatch.setenv("NODE_BATCH_GPU", "1")
        monkeypatch.delenv("NODE_FARGATE_VCPU", raising=False)
        monkeypatch.delenv("NODE_FARGATE_MEMORY_MB", raising=False)
        meters = _compute_meters(10_000)
        assert {m.service for m in meters} == {BATCH_SERVICE}
        assert {m.unit: m.quantity for m in meters}[BATCH_GPU_SECOND] == pytest.approx(10.0)

    def test_without_the_tier_env_fargate_routing_is_unchanged(self, monkeypatch):
        monkeypatch.delenv("NODE_COMPUTE_TIER", raising=False)
        monkeypatch.setenv("NODE_FARGATE_VCPU", "2")
        monkeypatch.setenv("NODE_FARGATE_MEMORY_MB", "4096")
        assert {m.service for m in _compute_meters(1000)} == {FARGATE_SERVICE}
