"""Property-based tests for health status computation.

**Health Status Computation** — For any success/failure counts,
health is ``unknown`` when total=0, ``error`` when error rate > 20%,
``degraded`` when 5-20%, ``healthy`` when < 5% with recent usage.

"""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.domain.models import HealthStatusLevel
from integrations.domain.services import compute_health_status

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

non_negative_int = st.integers(min_value=0, max_value=10_000)
positive_int = st.integers(min_value=1, max_value=10_000)
recent_datetime = st.just(datetime.now(UTC))


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestHealthStatusComputation:
    """Health Status Computation."""

    @settings(max_examples=100)
    @given(success=non_negative_int, failure=non_negative_int)
    def test_unknown_when_total_is_zero(self, success: int, failure: int) -> None:
        """When total (success + failure) is 0, health is always unknown."""
        # Force total = 0
        result = compute_health_status(0, 0)
        assert result.status == HealthStatusLevel.UNKNOWN

    @settings(max_examples=200)
    @given(success=non_negative_int, failure=non_negative_int)
    def test_error_band_when_error_rate_above_20_percent(self, success: int, failure: int) -> None:
        """When error rate > 20%, health is the canonical ``error`` band."""
        total = success + failure
        if total == 0:
            return  # Skip zero-total cases
        error_rate = failure / total
        if error_rate <= 0.20:
            return  # Only test cases where error rate > 20%

        result = compute_health_status(success, failure)
        assert result.status == HealthStatusLevel.ERROR

    @settings(max_examples=200)
    @given(success=positive_int, failure=non_negative_int)
    def test_degraded_when_error_rate_between_5_and_20_percent(
        self, success: int, failure: int
    ) -> None:
        """When error rate is between 5% and 20% (inclusive of 5%), health is degraded."""
        total = success + failure
        if total == 0:
            return
        error_rate = failure / total
        if error_rate < 0.05 or error_rate > 0.20:
            return  # Only test the 5-20% band

        result = compute_health_status(success, failure)
        assert result.status == HealthStatusLevel.DEGRADED

    @settings(max_examples=200)
    @given(success=positive_int, failure=non_negative_int)
    def test_healthy_when_error_rate_below_5_percent_with_recent_usage(
        self, success: int, failure: int
    ) -> None:
        """When error rate < 5% and there is recent successful usage, health is healthy."""
        total = success + failure
        if total == 0:
            return
        error_rate = failure / total
        if error_rate >= 0.05:
            return  # Only test < 5% cases

        result = compute_health_status(success, failure, last_successful_use_at=datetime.now(UTC))
        assert result.status == HealthStatusLevel.HEALTHY

    @settings(max_examples=200)
    @given(success=positive_int, failure=non_negative_int)
    def test_degraded_when_low_error_rate_but_no_recent_success(
        self, success: int, failure: int
    ) -> None:
        """When error rate < 5% but no recent successful use, health is degraded."""
        total = success + failure
        if total == 0:
            return
        error_rate = failure / total
        if error_rate >= 0.05:
            return

        result = compute_health_status(success, failure, last_successful_use_at=None)
        assert result.status == HealthStatusLevel.DEGRADED

    @settings(max_examples=200)
    @given(success=non_negative_int, failure=non_negative_int)
    def test_error_rate_correctly_computed(self, success: int, failure: int) -> None:
        """The returned error_rate_24h matches failure / total."""
        total = success + failure
        if total == 0:
            return

        result = compute_health_status(success, failure)
        expected_rate = round(failure / total, 4)
        assert result.error_rate_24h == expected_rate

    @settings(max_examples=200)
    @given(success=non_negative_int, failure=non_negative_int)
    def test_counts_preserved_in_result(self, success: int, failure: int) -> None:
        """The returned HealthStatus preserves the input counts."""
        total = success + failure
        if total == 0:
            return

        result = compute_health_status(success, failure)
        assert result.success_count_24h == success
        assert result.failure_count_24h == failure
