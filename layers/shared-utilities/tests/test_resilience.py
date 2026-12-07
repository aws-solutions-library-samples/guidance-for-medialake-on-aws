"""Tests for resilience module — CircuitBreaker, retry, and backoff.

Correctness Properties 7, 8.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.resilience import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitState,
    RetryConfig,
    calculate_backoff_delay,
    is_retryable_error,
    retry_with_backoff,
    with_retry,
)

# ---------------------------------------------------------------------------
# CircuitBreaker — State Transitions
# ---------------------------------------------------------------------------


class TestCircuitBreakerInit:
    """Test initial state of the general-purpose CircuitBreaker."""

    def test_initial_state_is_closed(self):
        cb = CircuitBreaker("test-svc")
        assert cb.state == CircuitState.CLOSED

    def test_custom_config(self):
        cfg = CircuitBreakerConfig(failure_threshold=2, recovery_timeout_seconds=10)
        cb = CircuitBreaker("test-svc", cfg)
        assert cb.config.failure_threshold == 2
        assert cb.config.recovery_timeout_seconds == 10

    def test_default_config_values(self):
        cb = CircuitBreaker("test-svc")
        assert cb.config.failure_threshold == 5
        assert cb.config.recovery_timeout_seconds == 30
        assert cb.config.half_open_requests == 3


class TestClosedToOpenTransition:
    """Test CLOSED → OPEN after failure_threshold consecutive failures."""

    def test_stays_closed_below_threshold(self):
        cfg = CircuitBreakerConfig(failure_threshold=3)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        for _ in range(2):
            with pytest.raises(RuntimeError):
                cb.call(failing)
        assert cb.state == CircuitState.CLOSED

    def test_opens_at_threshold(self):
        cfg = CircuitBreakerConfig(failure_threshold=3)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        for _ in range(3):
            with pytest.raises(RuntimeError):
                cb.call(failing)
        assert cb.state == CircuitState.OPEN

    def test_open_raises_without_calling_function(self):
        """OPEN raises without calling wrapped fn."""
        cfg = CircuitBreakerConfig(failure_threshold=1)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)
        assert cb.state == CircuitState.OPEN

        spy = MagicMock(return_value="ok")
        with pytest.raises(CircuitBreakerOpenError):
            cb.call(spy)
        spy.assert_not_called()


class TestOpenToHalfOpenTransition:
    """Test OPEN → HALF_OPEN after recovery timeout."""

    def test_transitions_after_timeout(self):
        cfg = CircuitBreakerConfig(failure_threshold=1, recovery_timeout_seconds=10)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)
        assert cb.state == CircuitState.OPEN

        # Simulate time passing beyond recovery timeout
        with patch("time.time", return_value=cb._last_failure_time + 11):
            assert cb.state == CircuitState.HALF_OPEN

    def test_stays_open_before_timeout(self):
        cfg = CircuitBreakerConfig(failure_threshold=1, recovery_timeout_seconds=60)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)

        with patch("time.time", return_value=cb._last_failure_time + 30):
            assert cb.state == CircuitState.OPEN


class TestHalfOpenTransitions:
    """Test HALF_OPEN → CLOSED (enough successes) and HALF_OPEN → OPEN (failure)."""

    def _make_half_open(self) -> CircuitBreaker:
        cfg = CircuitBreakerConfig(
            failure_threshold=1, recovery_timeout_seconds=1, half_open_requests=2
        )
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)
        # Force HALF_OPEN
        cb._state = CircuitState.HALF_OPEN
        cb._half_open_successes = 0
        return cb

    def test_half_open_closes_after_enough_successes(self):
        cb = self._make_half_open()
        success_fn = MagicMock(return_value="ok")
        # Need 2 successes to close
        cb.call(success_fn)
        assert cb.state == CircuitState.HALF_OPEN
        cb.call(success_fn)
        assert cb.state == CircuitState.CLOSED

    def test_half_open_reopens_on_failure(self):
        cb = self._make_half_open()
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)
        assert cb.state == CircuitState.OPEN

    def test_success_in_closed_resets_failure_count(self):
        cfg = CircuitBreakerConfig(failure_threshold=3)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        success_fn = MagicMock(return_value="ok")
        # 2 failures, then success
        for _ in range(2):
            with pytest.raises(RuntimeError):
                cb.call(failing)
        cb.call(success_fn)
        assert cb._failure_count == 0


class TestCircuitBreakerReset:
    """Test manual reset."""

    def test_reset_returns_to_closed(self):
        cfg = CircuitBreakerConfig(failure_threshold=1)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))
        with pytest.raises(RuntimeError):
            cb.call(failing)
        assert cb.state == CircuitState.OPEN
        cb.reset()
        assert cb.state == CircuitState.CLOSED
        assert cb._failure_count == 0


class TestCircuitBreakerCall:
    """Test call() passes args/kwargs correctly."""

    def test_passes_args_and_kwargs(self):
        cb = CircuitBreaker("svc")
        fn = MagicMock(return_value=42)
        result = cb.call(fn, "a", "b", key="val")
        fn.assert_called_once_with("a", "b", key="val")
        assert result == 42


# ---------------------------------------------------------------------------
# calculate_backoff_delay
# ---------------------------------------------------------------------------


class TestCalculateBackoffDelay:
    """Test exponential backoff calculation."""

    def test_attempt_zero_returns_base_delay(self):
        cfg = RetryConfig(base_delay_ms=100, max_delay_ms=2000)
        assert calculate_backoff_delay(0, cfg) == 0.1  # 100ms

    def test_attempt_one_doubles(self):
        cfg = RetryConfig(base_delay_ms=100, max_delay_ms=2000)
        assert calculate_backoff_delay(1, cfg) == 0.2  # 200ms

    def test_capped_at_max_delay(self):
        cfg = RetryConfig(base_delay_ms=100, max_delay_ms=500)
        delay = calculate_backoff_delay(10, cfg)
        assert delay == 0.5  # 500ms cap

    def test_large_attempt_stays_bounded(self):
        cfg = RetryConfig(base_delay_ms=100, max_delay_ms=2000)
        delay = calculate_backoff_delay(100, cfg)
        assert delay <= 2.0


# ---------------------------------------------------------------------------
# is_retryable_error
# ---------------------------------------------------------------------------


class TestIsRetryableError:
    """Test retryable error detection."""

    def test_retryable_error_returns_true(self):
        class ThrottlingException(Exception):  # noqa: N818
            pass

        cfg = RetryConfig()
        assert is_retryable_error(ThrottlingException(), cfg) is True

    def test_non_retryable_error_returns_false(self):
        cfg = RetryConfig()
        assert is_retryable_error(ValueError("bad"), cfg) is False


# ---------------------------------------------------------------------------
# with_retry decorator
# ---------------------------------------------------------------------------


class TestWithRetryDecorator:
    """Test the with_retry() decorator."""

    def test_succeeds_on_first_try(self):
        @with_retry()
        def ok():
            return "done"

        assert ok() == "done"

    @patch("shared_utilities.resilience.time.sleep")
    def test_retries_on_retryable_error(self, mock_sleep):
        call_count = 0

        class ThrottlingException(Exception):  # noqa: N818
            pass

        @with_retry(RetryConfig(max_attempts=3, base_delay_ms=10, max_delay_ms=100))
        def flaky():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ThrottlingException("throttled")
            return "ok"

        assert flaky() == "ok"
        assert call_count == 3

    def test_raises_non_retryable_immediately(self):
        @with_retry(RetryConfig(max_attempts=3))
        def bad():
            raise ValueError("not retryable")

        with pytest.raises(ValueError, match="not retryable"):
            bad()

    @patch("shared_utilities.resilience.time.sleep")
    def test_exhausts_retries_and_raises(self, mock_sleep):
        class ThrottlingException(Exception):  # noqa: N818
            pass

        @with_retry(RetryConfig(max_attempts=2, base_delay_ms=10, max_delay_ms=100))
        def always_fail():
            raise ThrottlingException("throttled")

        with pytest.raises(ThrottlingException):
            always_fail()


# ---------------------------------------------------------------------------
# retry_with_backoff function
# ---------------------------------------------------------------------------


class TestRetryWithBackoff:
    """Test the retry_with_backoff() standalone function."""

    def test_succeeds_immediately(self):
        result = retry_with_backoff(lambda: "ok")
        assert result == "ok"

    @patch("shared_utilities.resilience.time.sleep")
    def test_retries_and_succeeds(self, mock_sleep):
        call_count = 0

        class ThrottlingException(Exception):  # noqa: N818
            pass

        def flaky():
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ThrottlingException("throttled")
            return "recovered"

        cfg = RetryConfig(max_attempts=3, base_delay_ms=10, max_delay_ms=100)
        result = retry_with_backoff(flaky, cfg)
        assert result == "recovered"


# ---------------------------------------------------------------------------
# Property-Based Tests (Hypothesis)
# ---------------------------------------------------------------------------


class TestBackoffDelayProperty:
    """Backoff delay is bounded by max."""

    @settings(max_examples=300)
    @given(
        attempt=st.integers(min_value=0, max_value=100),
        base_delay_ms=st.integers(min_value=1, max_value=5000),
        max_delay_ms=st.integers(min_value=1, max_value=60000),
    )
    def test_delay_never_exceeds_max(self, attempt: int, base_delay_ms: int, max_delay_ms: int):
        """For any attempt and config, delay ≤ max_delay_ms / 1000."""
        cfg = RetryConfig(base_delay_ms=base_delay_ms, max_delay_ms=max_delay_ms)
        delay = calculate_backoff_delay(attempt, cfg)
        assert delay <= max_delay_ms / 1000.0


class TestCircuitBreakerThresholdProperty:
    """Circuit breaker transitions to OPEN after threshold failures."""

    @settings(max_examples=100)
    @given(threshold=st.integers(min_value=1, max_value=20))
    def test_opens_after_exactly_threshold_failures(self, threshold: int):
        """After exactly N failures the state is OPEN."""
        cfg = CircuitBreakerConfig(failure_threshold=threshold)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))

        for _i in range(threshold):
            with pytest.raises(RuntimeError):
                cb.call(failing)

        assert cb.state == CircuitState.OPEN

    @settings(max_examples=100)
    @given(threshold=st.integers(min_value=1, max_value=20))
    def test_open_rejects_without_calling(self, threshold: int):
        """When OPEN, call() raises CircuitBreakerOpenError without invoking fn."""
        cfg = CircuitBreakerConfig(failure_threshold=threshold)
        cb = CircuitBreaker("svc", cfg)
        failing = MagicMock(side_effect=RuntimeError("fail"))

        for _ in range(threshold):
            with pytest.raises(RuntimeError):
                cb.call(failing)

        spy = MagicMock(return_value="ok")
        with pytest.raises(CircuitBreakerOpenError):
            cb.call(spy)
        spy.assert_not_called()
