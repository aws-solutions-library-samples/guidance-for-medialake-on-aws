"""Property-based tests for retry strategy with exponential backoff.

**Retry Exponential Backoff**

For any retryable error, the retry delays SHALL follow exponential backoff where
delay_n = min(base_delay * 2^n, max_delay), and total attempts SHALL not exceed max_attempts.
"""

from unittest.mock import patch

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from shared_utilities.resilience import (
    RetryConfig,
    calculate_backoff_delay,
    is_retryable_error,
    retry_with_backoff,
    with_retry,
)

# Strategies for generating test data
retry_config_strategy = st.builds(
    RetryConfig,
    max_attempts=st.integers(min_value=1, max_value=5),
    base_delay_ms=st.integers(min_value=10, max_value=500),
    max_delay_ms=st.integers(min_value=500, max_value=5000),
)


class TestExponentialBackoffCalculation:
    """Property tests for exponential backoff delay calculation."""

    @settings(max_examples=100)
    @given(
        attempt=st.integers(min_value=0, max_value=10),
        base_delay_ms=st.integers(min_value=1, max_value=1000),
        max_delay_ms=st.integers(min_value=1000, max_value=10000),
    )
    def test_backoff_follows_exponential_formula(
        self, attempt: int, base_delay_ms: int, max_delay_ms: int
    ) -> None:
        """Property: Delay follows delay_n = min(base_delay * 2^n, max_delay).

        **Retry Exponential Backoff**
        """
        config = RetryConfig(
            base_delay_ms=base_delay_ms,
            max_delay_ms=max_delay_ms,
        )

        delay = calculate_backoff_delay(attempt, config)
        expected_delay_ms = min(base_delay_ms * (2**attempt), max_delay_ms)
        expected_delay_seconds = expected_delay_ms / 1000.0

        assert delay == expected_delay_seconds

    @settings(max_examples=100)
    @given(
        attempt=st.integers(min_value=0, max_value=20),
        config=retry_config_strategy,
    )
    def test_backoff_never_exceeds_max_delay(self, attempt: int, config: RetryConfig) -> None:
        """Property: Delay never exceeds max_delay_ms.

        **Retry Exponential Backoff**
        """
        delay = calculate_backoff_delay(attempt, config)
        max_delay_seconds = config.max_delay_ms / 1000.0

        assert delay <= max_delay_seconds

    @settings(max_examples=100)
    @given(config=retry_config_strategy)
    def test_backoff_increases_monotonically_until_cap(self, config: RetryConfig) -> None:
        """Property: Delay increases with each attempt until reaching max."""
        delays = [calculate_backoff_delay(i, config) for i in range(10)]

        # Delays should be monotonically non-decreasing
        for i in range(1, len(delays)):
            assert delays[i] >= delays[i - 1]

    @settings(max_examples=100)
    @given(config=retry_config_strategy)
    def test_first_delay_equals_base_delay(self, config: RetryConfig) -> None:
        """Property: First retry (attempt 0) uses base_delay."""
        delay = calculate_backoff_delay(0, config)
        expected = min(config.base_delay_ms, config.max_delay_ms) / 1000.0

        assert delay == expected


class TestRetryableErrorDetection:
    """Property tests for retryable error detection."""

    @settings(max_examples=100)
    @given(
        error_name=st.sampled_from(
            [
                "ThrottlingException",
                "TooManyRequestsException",
                "ServiceUnavailableException",
                "InternalServerError",
            ]
        )
    )
    def test_configured_errors_are_retryable(self, error_name: str) -> None:
        """Property: Errors in retryable_errors list are detected as retryable.

        **Retry Exponential Backoff**
        """
        config = RetryConfig()

        # Create an exception with the given name
        error_class = type(error_name, (Exception,), {})
        error = error_class("Test error")

        assert is_retryable_error(error, config)

    @settings(max_examples=100)
    @given(
        error_name=st.sampled_from(
            [
                "ValidationError",
                "NotFoundError",
                "AuthorizationError",
                "ValueError",
                "KeyError",
            ]
        )
    )
    def test_non_configured_errors_are_not_retryable(self, error_name: str) -> None:
        """Property: Errors not in retryable_errors list are not retryable.

        **Retry Exponential Backoff**
        """
        config = RetryConfig()

        error_class = type(error_name, (Exception,), {})
        error = error_class("Test error")

        assert not is_retryable_error(error, config)


class TestRetryBehavior:
    """Property tests for retry execution behavior."""

    @settings(max_examples=50)
    @given(config=retry_config_strategy)
    def test_retries_do_not_exceed_max_attempts(self, config: RetryConfig) -> None:
        """Property: Total attempts never exceed max_attempts.

        **Retry Exponential Backoff**
        """
        call_count = 0

        # Create a retryable error
        class ThrottlingException(Exception):
            pass

        def failing_func() -> None:
            nonlocal call_count
            call_count += 1
            raise ThrottlingException("Throttled")

        with patch("shared_utilities.resilience.time.sleep"):
            with pytest.raises(ThrottlingException):
                retry_with_backoff(failing_func, config)

        assert call_count == config.max_attempts

    @settings(max_examples=50)
    @given(config=retry_config_strategy)
    def test_non_retryable_error_fails_immediately(self, config: RetryConfig) -> None:
        """Property: Non-retryable errors fail without retry.

        **Retry Exponential Backoff**
        """
        call_count = 0

        def failing_func() -> None:
            nonlocal call_count
            call_count += 1
            raise ValueError("Not retryable")

        with pytest.raises(ValueError):
            retry_with_backoff(failing_func, config)

        # Should only be called once (no retries)
        assert call_count == 1

    @settings(max_examples=50)
    @given(
        config=retry_config_strategy,
        success_on_attempt=st.integers(min_value=1, max_value=5),
    )
    def test_returns_on_success_before_max_attempts(
        self, config: RetryConfig, success_on_attempt: int
    ) -> None:
        """Property: Returns result when function succeeds before max_attempts."""
        assume(success_on_attempt <= config.max_attempts)

        call_count = 0

        class ThrottlingException(Exception):
            pass

        def eventually_succeeds() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < success_on_attempt:
                raise ThrottlingException("Throttled")
            return "success"

        with patch("shared_utilities.resilience.time.sleep"):
            result = retry_with_backoff(eventually_succeeds, config)

        assert result == "success"
        assert call_count == success_on_attempt

    @settings(max_examples=50)
    @given(config=retry_config_strategy)
    def test_decorator_respects_max_attempts(self, config: RetryConfig) -> None:
        """Property: Decorator also respects max_attempts limit."""
        call_count = 0

        class ThrottlingException(Exception):
            pass

        @with_retry(config)
        def failing_func() -> None:
            nonlocal call_count
            call_count += 1
            raise ThrottlingException("Throttled")

        with patch("shared_utilities.resilience.time.sleep"):
            with pytest.raises(ThrottlingException):
                failing_func()

        assert call_count == config.max_attempts


class TestRetryDelayTiming:
    """Property tests for retry delay timing."""

    @settings(max_examples=50)
    @given(config=retry_config_strategy)
    def test_delays_are_applied_between_retries(self, config: RetryConfig) -> None:
        """Property: Sleep is called with correct delays between retries.

        **Retry Exponential Backoff**
        """
        assume(config.max_attempts >= 2)

        class ThrottlingException(Exception):
            pass

        def failing_func() -> None:
            raise ThrottlingException("Throttled")

        sleep_calls = []

        def mock_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        with patch("shared_utilities.resilience.time.sleep", side_effect=mock_sleep):
            with pytest.raises(ThrottlingException):
                retry_with_backoff(failing_func, config)

        # Should have max_attempts - 1 sleep calls (no sleep after last attempt)
        assert len(sleep_calls) == config.max_attempts - 1

        # Verify each delay follows exponential backoff
        for i, actual_delay in enumerate(sleep_calls):
            expected_delay = calculate_backoff_delay(i, config)
            assert actual_delay == expected_delay
