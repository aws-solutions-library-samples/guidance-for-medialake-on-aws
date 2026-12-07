"""Unit tests and property-based tests for the CircuitBreaker state machine.

Tests cover:
- CLOSED → OPEN → HALF_OPEN → CLOSED transitions
- Consecutive failure counter reset on success
- CircuitBreakerOpenError raised when circuit is open
- **Circuit Breaker State Machine**
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.satellite_client import CircuitBreaker, CircuitBreakerState

# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------


class TestCircuitBreakerInitialState:
    """Test initial state of the circuit breaker."""

    def test_initial_state_is_closed(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        assert cb.state == CircuitBreakerState.CLOSED

    def test_initial_consecutive_failures_is_zero(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        assert cb.consecutive_failures == 0

    def test_initial_allow_request_is_true(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        assert cb.allow_request() is True

    def test_initial_check_does_not_raise(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        cb.check()  # Should not raise


class TestClosedToOpen:
    """Test CLOSED → OPEN transition after threshold failures."""

    def test_stays_closed_below_threshold(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(4):
            cb.record_failure()
        assert cb.state == CircuitBreakerState.CLOSED
        assert cb.consecutive_failures == 4
        assert cb.allow_request() is True

    def test_opens_at_threshold(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN
        assert cb.consecutive_failures == 5

    def test_opens_above_threshold(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(7):
            cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN
        assert cb.consecutive_failures == 7

    def test_check_raises_when_open(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()
        with pytest.raises(CircuitBreakerOpenError):
            cb.check()

    def test_allow_request_false_when_open(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()
        assert cb.allow_request() is False


class TestOpenToHalfOpen:
    """Test OPEN → HALF_OPEN transition after reset timeout."""

    def test_transitions_to_half_open_after_timeout(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN

        # Simulate time passing beyond reset timeout
        with patch("time.monotonic", return_value=cb._last_failure_time + 61):
            assert cb.state == CircuitBreakerState.HALF_OPEN

    def test_stays_open_before_timeout(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()

        with patch("time.monotonic", return_value=cb._last_failure_time + 30):
            assert cb.state == CircuitBreakerState.OPEN

    def test_allow_request_true_in_half_open(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()

        with patch("time.monotonic", return_value=cb._last_failure_time + 61):
            assert cb.allow_request() is True

    def test_check_does_not_raise_in_half_open(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()

        with patch("time.monotonic", return_value=cb._last_failure_time + 61):
            cb.check()  # Should not raise


class TestHalfOpenTransitions:
    """Test HALF_OPEN → CLOSED (on success) and HALF_OPEN → OPEN (on failure)."""

    def test_half_open_success_closes_circuit(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()

        # Move to HALF_OPEN by advancing time
        with patch("time.monotonic", return_value=cb._last_failure_time + 61):
            assert cb.state == CircuitBreakerState.HALF_OPEN
            cb.record_success()

        assert cb.state == CircuitBreakerState.CLOSED
        assert cb.consecutive_failures == 0

    def test_half_open_failure_reopens_circuit(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        for _ in range(5):
            cb.record_failure()

        # Move to HALF_OPEN by advancing time, then fail
        with patch("time.monotonic", return_value=cb._last_failure_time + 61):
            assert cb.state == CircuitBreakerState.HALF_OPEN

        # Record failure (this calls time.monotonic internally)
        cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN
        assert cb.consecutive_failures == 6


class TestSuccessResetsFailures:
    """Test that record_success() resets consecutive_failures to 0."""

    def test_success_resets_counter_from_nonzero(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        cb.record_failure()
        cb.record_failure()
        assert cb.consecutive_failures == 2
        cb.record_success()
        assert cb.consecutive_failures == 0
        assert cb.state == CircuitBreakerState.CLOSED

    def test_success_on_fresh_breaker(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        cb.record_success()
        assert cb.consecutive_failures == 0
        assert cb.state == CircuitBreakerState.CLOSED

    def test_success_clears_last_failure_time(self):
        cb = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)
        cb.record_failure()
        assert cb._last_failure_time is not None
        cb.record_success()
        assert cb._last_failure_time is None


class TestCustomThresholds:
    """Test circuit breaker with non-default thresholds."""

    def test_threshold_of_one(self):
        cb = CircuitBreaker(failure_threshold=1, reset_timeout_seconds=10)
        cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN

    def test_large_threshold(self):
        cb = CircuitBreaker(failure_threshold=100, reset_timeout_seconds=60)
        for _ in range(99):
            cb.record_failure()
        assert cb.state == CircuitBreakerState.CLOSED
        cb.record_failure()
        assert cb.state == CircuitBreakerState.OPEN


# ---------------------------------------------------------------------------
# Circuit Breaker State Machine (Hypothesis)
# ---------------------------------------------------------------------------


# Strategy: generate a sequence of "success" and "failure" actions
action_strategy = st.lists(
    st.sampled_from(["success", "failure"]),
    min_size=1,
    max_size=50,
)


class TestCircuitBreakerProperty:
    """Circuit Breaker State Machine.


    For any sequence of success/failure calls, the circuit breaker state
    machine invariants hold:
    - consecutive_failures is monotonically increasing until a success resets it to 0
    - State is OPEN iff consecutive_failures >= threshold
    - After a success, state is always CLOSED and consecutive_failures is 0
    """

    @settings(max_examples=200)
    @given(
        actions=action_strategy,
        threshold=st.integers(min_value=1, max_value=20),
    )
    def test_state_machine_invariants(self, actions: list[str], threshold: int):
        """For any sequence of success/failure calls, invariants hold."""
        cb = CircuitBreaker(failure_threshold=threshold, reset_timeout_seconds=60)

        consecutive_failures = 0

        for action in actions:
            if action == "success":
                cb.record_success()
                consecutive_failures = 0

                # After success: state is CLOSED, failures reset to 0
                assert cb.state == CircuitBreakerState.CLOSED, (
                    f"After success, state should be CLOSED, got {cb.state}"
                )
                assert cb.consecutive_failures == 0, (
                    f"After success, failures should be 0, got {cb.consecutive_failures}"
                )
            else:
                cb.record_failure()
                consecutive_failures += 1

                # consecutive_failures tracks correctly
                assert cb.consecutive_failures == consecutive_failures, (
                    f"Expected {consecutive_failures} failures, got {cb.consecutive_failures}"
                )

                # State is OPEN iff consecutive_failures >= threshold
                if consecutive_failures >= threshold:
                    assert cb.state == CircuitBreakerState.OPEN, (
                        f"With {consecutive_failures} >= {threshold} failures, "
                        f"state should be OPEN, got {cb.state}"
                    )
                else:
                    assert cb.state == CircuitBreakerState.CLOSED, (
                        f"With {consecutive_failures} < {threshold} failures, "
                        f"state should be CLOSED, got {cb.state}"
                    )

    @settings(max_examples=200)
    @given(
        pre_failures=st.integers(min_value=0, max_value=10),
        threshold=st.integers(min_value=1, max_value=20),
    )
    def test_success_always_resets(self, pre_failures: int, threshold: int):
        """A success at any point resets consecutive_failures to 0 and closes the circuit."""
        cb = CircuitBreaker(failure_threshold=threshold, reset_timeout_seconds=60)

        for _ in range(pre_failures):
            cb.record_failure()

        cb.record_success()

        assert cb.consecutive_failures == 0
        assert cb.state == CircuitBreakerState.CLOSED

    @settings(max_examples=100)
    @given(
        threshold=st.integers(min_value=1, max_value=20),
    )
    def test_open_rejects_requests(self, threshold: int):
        """When circuit is OPEN, check() raises and allow_request() returns False."""
        cb = CircuitBreaker(failure_threshold=threshold, reset_timeout_seconds=60)

        for _ in range(threshold):
            cb.record_failure()

        assert cb.state == CircuitBreakerState.OPEN
        assert cb.allow_request() is False

        with pytest.raises(CircuitBreakerOpenError):
            cb.check()
