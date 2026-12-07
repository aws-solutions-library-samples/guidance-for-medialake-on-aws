"""Resilience patterns for Media Lake Lambda functions.

Provides general-purpose circuit breaker and retry patterns for handling
transient failures and preventing cascading failures in distributed systems.

Usage:
    from shared_utilities.resilience import CircuitBreaker, CircuitBreakerConfig, with_retry

    breaker = CircuitBreaker("cognito", CircuitBreakerConfig(failure_threshold=3))
    result = breaker.call(cognito_client.admin_get_user, Username="test")

    @with_retry()
    def call_external():
        return client.make_request()
"""

import functools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, TypeVar

from shared_utilities.exceptions import CircuitBreakerOpenError

logger = logging.getLogger(__name__)

T = TypeVar("T")


class CircuitState(Enum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreakerConfig:
    """Configuration for circuit breaker behavior.

    Attributes:
        failure_threshold: Number of consecutive failures before opening circuit.
        recovery_timeout_seconds: Time to wait before attempting recovery.
        half_open_requests: Number of successful requests needed to close circuit.
    """

    failure_threshold: int = 5
    recovery_timeout_seconds: int = 30
    half_open_requests: int = 3


@dataclass
class RetryConfig:
    """Configuration for retry behavior with exponential backoff.

    Attributes:
        max_attempts: Maximum number of retry attempts.
        base_delay_ms: Initial delay in milliseconds.
        max_delay_ms: Maximum delay cap in milliseconds.
        retryable_errors: Tuple of error names that should trigger retries.
    """

    max_attempts: int = 3
    base_delay_ms: int = 100
    max_delay_ms: int = 2000
    retryable_errors: tuple[str, ...] = (
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceUnavailableException",
        "InternalServerError",
    )


class CircuitBreaker:
    """Circuit breaker for preventing cascading failures.

    State transitions:
        CLOSED -> OPEN: After failure_threshold consecutive failures
        OPEN -> HALF_OPEN: After recovery_timeout_seconds elapses
        HALF_OPEN -> CLOSED: After half_open_requests successes
        HALF_OPEN -> OPEN: On any failure

    Example::

        breaker = CircuitBreaker("cognito", CircuitBreakerConfig(failure_threshold=3))
        result = breaker.call(cognito_client.admin_get_user, Username="test")
    """

    def __init__(self, name: str, config: CircuitBreakerConfig | None = None) -> None:
        self.name = name
        self.config = config or CircuitBreakerConfig()
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time: float = 0
        self._half_open_successes = 0

    @property
    def state(self) -> CircuitState:
        """Get current circuit state, checking for timeout-based transitions."""
        if (
            self._state == CircuitState.OPEN
            and time.time() - self._last_failure_time > self.config.recovery_timeout_seconds
        ):
            self._state = CircuitState.HALF_OPEN
            self._half_open_successes = 0
        return self._state

    def call(self, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Execute a function through the circuit breaker.

        Args:
            func: Function to execute.
            *args: Positional arguments for the function.
            **kwargs: Keyword arguments for the function.

        Returns:
            Result of the function call.

        Raises:
            CircuitBreakerOpenError: If circuit is open.
        """
        current_state = self.state  # May transition OPEN -> HALF_OPEN

        if current_state == CircuitState.OPEN:
            raise CircuitBreakerOpenError(self.name)

        try:
            result = func(*args, **kwargs)
            self._on_success()
            return result
        except Exception:
            self._on_failure()
            raise

    def reset(self) -> None:
        """Reset circuit breaker to initial CLOSED state."""
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time = 0
        self._half_open_successes = 0

    def _on_success(self) -> None:
        """Handle successful call."""
        if self._state == CircuitState.HALF_OPEN:
            self._half_open_successes += 1
            if self._half_open_successes >= self.config.half_open_requests:
                self._state = CircuitState.CLOSED
                self._failure_count = 0
        else:
            self._failure_count = 0

    def _on_failure(self) -> None:
        """Handle failed call."""
        self._failure_count += 1
        self._last_failure_time = time.time()

        if (
            self._state == CircuitState.HALF_OPEN
            or self._failure_count >= self.config.failure_threshold
        ):
            self._state = CircuitState.OPEN


def calculate_backoff_delay(attempt: int, config: RetryConfig) -> float:
    """Calculate exponential backoff delay for a retry attempt.

    Formula: min(base_delay_ms * 2^attempt, max_delay_ms) / 1000.0

    Args:
        attempt: Current attempt number (0-indexed).
        config: Retry configuration.

    Returns:
        Delay in seconds.
    """
    delay_ms = min(config.base_delay_ms * (2**attempt), config.max_delay_ms)
    return delay_ms / 1000.0


def is_retryable_error(error: Exception, config: RetryConfig) -> bool:
    """Check if an error should trigger a retry.

    Args:
        error: The exception that occurred.
        config: Retry configuration with retryable error types.

    Returns:
        True if the error type name is in config.retryable_errors.
    """
    error_name = type(error).__name__
    return error_name in config.retryable_errors


def with_retry(config: RetryConfig | None = None) -> Callable:
    """Decorator for adding retry logic with exponential backoff.

    Args:
        config: Retry configuration (uses defaults if not provided).

    Returns:
        Decorator function.

    Example::

        @with_retry(RetryConfig(max_attempts=3))
        def call_external_service():
            return client.make_request()
    """
    retry_config = config or RetryConfig()

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_error: Exception | None = None

            for attempt in range(retry_config.max_attempts):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    last_error = e

                    if not is_retryable_error(e, retry_config):
                        raise

                    if attempt < retry_config.max_attempts - 1:
                        delay = calculate_backoff_delay(attempt, retry_config)
                        logger.warning(
                            "Retry attempt %d/%d after error: %s (delay: %.3fs)",
                            attempt + 1,
                            retry_config.max_attempts,
                            e,
                            delay,
                        )
                        time.sleep(delay)

            if last_error:
                raise last_error
            raise RuntimeError("Retry logic error: no result or error")

        return wrapper

    return decorator


def retry_with_backoff[T](
    func: Callable[..., T],
    config: RetryConfig | None = None,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Execute a function with retry logic and exponential backoff.

    Args:
        func: Function to execute.
        config: Retry configuration (uses defaults if not provided).
        *args: Positional arguments for the function.
        **kwargs: Keyword arguments for the function.

    Returns:
        Result of the function call.

    Raises:
        Exception: The last exception if all retries are exhausted.
    """
    retry_config = config or RetryConfig()
    last_error: Exception | None = None

    for attempt in range(retry_config.max_attempts):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            last_error = e

            if not is_retryable_error(e, retry_config):
                raise

            if attempt < retry_config.max_attempts - 1:
                delay = calculate_backoff_delay(attempt, retry_config)
                logger.warning(
                    "Retry attempt %d/%d after error: %s (delay: %.3fs)",
                    attempt + 1,
                    retry_config.max_attempts,
                    e,
                    delay,
                )
                time.sleep(delay)

    if last_error:
        raise last_error
    raise RuntimeError("Retry logic error: no result or error")
