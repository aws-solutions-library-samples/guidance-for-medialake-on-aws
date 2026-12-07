"""Property-based tests for circuit breaker state machine.

**Circuit Breaker State Machine**

For any circuit breaker, the state transitions SHALL follow:
CLOSED → OPEN (after failure_threshold failures) → HALF_OPEN (after recovery_timeout)
→ CLOSED (after half_open_requests successes) or back to OPEN (on any failure).
"""

import time
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.resilience import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitState,
)

# Strategies for generating test data
circuit_config_strategy = st.builds(
    CircuitBreakerConfig,
    failure_threshold=st.integers(min_value=1, max_value=10),
    recovery_timeout_seconds=st.integers(min_value=1, max_value=60),
    half_open_requests=st.integers(min_value=1, max_value=5),
)


class TestCircuitBreakerStateTransitions:
    """Property tests for circuit breaker state machine transitions."""

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_starts_in_closed_state(self, config: CircuitBreakerConfig) -> None:
        """Property: Circuit breaker always starts in CLOSED state."""
        breaker = CircuitBreaker("test", config)
        assert breaker.state == CircuitState.CLOSED

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_opens_after_failure_threshold(self, config: CircuitBreakerConfig) -> None:
        """Property: Circuit opens after exactly failure_threshold consecutive failures.

        **Circuit Breaker State Machine**
        """
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        # Cause exactly failure_threshold - 1 failures
        for _ in range(config.failure_threshold - 1):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        # Should still be closed
        assert breaker.state == CircuitState.CLOSED
        assert breaker._failure_count == config.failure_threshold - 1

        # One more failure should open the circuit
        try:
            breaker.call(failing_func)
        except RuntimeError:
            pass

        assert breaker.state == CircuitState.OPEN
        assert breaker._failure_count == config.failure_threshold

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_rejects_requests_when_open(self, config: CircuitBreakerConfig) -> None:
        """Property: Open circuit rejects all requests with CircuitBreakerOpenError.

        **Circuit Breaker State Machine**
        """
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        # Open the circuit
        for _ in range(config.failure_threshold):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        assert breaker.state == CircuitState.OPEN

        # Subsequent calls should raise CircuitBreakerOpenError
        def success_func() -> str:
            return "success"

        with pytest.raises(CircuitBreakerOpenError) as exc_info:
            breaker.call(success_func)

        assert exc_info.value.service_name == "test"

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_transitions_to_half_open_after_timeout(self, config: CircuitBreakerConfig) -> None:
        """Property: Circuit transitions to HALF_OPEN after recovery_timeout.

        **Circuit Breaker State Machine**
        """
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        # Open the circuit
        for _ in range(config.failure_threshold):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        assert breaker.state == CircuitState.OPEN

        # Simulate time passing beyond recovery timeout
        with patch.object(time, "time") as mock_time:
            # Set time to after recovery timeout
            mock_time.return_value = (
                breaker._last_failure_time + config.recovery_timeout_seconds + 1
            )

            # Accessing state should trigger transition
            assert breaker.state == CircuitState.HALF_OPEN

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_closes_after_half_open_successes(self, config: CircuitBreakerConfig) -> None:
        """Property: Circuit closes after half_open_requests successes in HALF_OPEN state.

        **Circuit Breaker State Machine**
        """
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        def success_func() -> str:
            return "success"

        # Open the circuit
        for _ in range(config.failure_threshold):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        # Manually set to half-open (simulating timeout)
        breaker._state = CircuitState.HALF_OPEN
        breaker._half_open_successes = 0

        # Execute half_open_requests - 1 successful calls
        for _ in range(config.half_open_requests - 1):
            breaker.call(success_func)
            assert breaker.state == CircuitState.HALF_OPEN

        # One more success should close the circuit
        breaker.call(success_func)
        assert breaker.state == CircuitState.CLOSED
        assert breaker._failure_count == 0

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_reopens_on_half_open_failure(self, config: CircuitBreakerConfig) -> None:
        """Property: Any failure in HALF_OPEN state reopens the circuit.

        **Circuit Breaker State Machine**
        """
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        def success_func() -> str:
            return "success"

        # Set to half-open state
        breaker._state = CircuitState.HALF_OPEN
        breaker._half_open_successes = 0

        # Execute some successes (but not enough to close)
        if config.half_open_requests > 1:
            for _ in range(config.half_open_requests - 1):
                breaker.call(success_func)

        # A failure should reopen the circuit
        try:
            breaker.call(failing_func)
        except RuntimeError:
            pass

        assert breaker.state == CircuitState.OPEN

    @settings(max_examples=100)
    @given(config=circuit_config_strategy, num_successes=st.integers(min_value=1, max_value=10))
    def test_success_resets_failure_count(
        self, config: CircuitBreakerConfig, num_successes: int
    ) -> None:
        """Property: Successful calls reset failure count in CLOSED state."""
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        def success_func() -> str:
            return "success"

        # Cause some failures (but not enough to open)
        failures_to_cause = min(config.failure_threshold - 1, 3)
        for _ in range(failures_to_cause):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        assert breaker._failure_count == failures_to_cause

        # A success should reset the count
        breaker.call(success_func)
        assert breaker._failure_count == 0
        assert breaker.state == CircuitState.CLOSED

    @settings(max_examples=100)
    @given(config=circuit_config_strategy)
    def test_reset_returns_to_initial_state(self, config: CircuitBreakerConfig) -> None:
        """Property: Reset always returns circuit to initial CLOSED state."""
        breaker = CircuitBreaker("test", config)

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        # Open the circuit
        for _ in range(config.failure_threshold):
            try:
                breaker.call(failing_func)
            except RuntimeError:
                pass

        assert breaker.state == CircuitState.OPEN

        # Reset should return to initial state
        breaker.reset()
        assert breaker.state == CircuitState.CLOSED
        assert breaker._failure_count == 0


class TestCircuitBreakerStateInvariants:
    """Invariant tests for circuit breaker."""

    @settings(max_examples=100)
    @given(
        config=circuit_config_strategy,
        operations=st.lists(
            st.sampled_from(["success", "failure"]),
            min_size=1,
            max_size=50,
        ),
    )
    def test_state_is_always_valid(
        self, config: CircuitBreakerConfig, operations: list[str]
    ) -> None:
        """Invariant: State is always one of the valid CircuitState values."""
        breaker = CircuitBreaker("test", config)

        def success_func() -> str:
            return "success"

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        for op in operations:
            try:
                if op == "success":
                    breaker.call(success_func)
                else:
                    breaker.call(failing_func)
            except (RuntimeError, CircuitBreakerOpenError):
                pass

            # State should always be valid
            assert breaker.state in [
                CircuitState.CLOSED,
                CircuitState.OPEN,
                CircuitState.HALF_OPEN,
            ]

    @settings(max_examples=100)
    @given(
        config=circuit_config_strategy,
        operations=st.lists(
            st.sampled_from(["success", "failure"]),
            min_size=1,
            max_size=50,
        ),
    )
    def test_failure_count_never_negative(
        self, config: CircuitBreakerConfig, operations: list[str]
    ) -> None:
        """Invariant: Failure count is never negative."""
        breaker = CircuitBreaker("test", config)

        def success_func() -> str:
            return "success"

        def failing_func() -> None:
            raise RuntimeError("Simulated failure")

        for op in operations:
            try:
                if op == "success":
                    breaker.call(success_func)
                else:
                    breaker.call(failing_func)
            except (RuntimeError, CircuitBreakerOpenError):
                pass

            assert breaker._failure_count >= 0
