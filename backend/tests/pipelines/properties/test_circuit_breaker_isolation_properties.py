"""Property-based tests for circuit breaker environment isolation.

State changes in env E1 don't affect env E2.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.services import CircuitBreaker, CircuitBreakerState

env_strategy = st.sampled_from(["development", "staging", "production"])


class TestCircuitBreakerEnvironmentIsolation:
    """Circuit Breaker Environment Isolation."""

    @settings(max_examples=100, deadline=None)
    @given(
        env1=env_strategy,
        env2=env_strategy,
        threshold=st.integers(min_value=1, max_value=5),
    )
    def test_env_isolation_state_changes(self, env1, env2, threshold):
        """

        State changes in env E1 don't affect env E2.
        """
        if env1 == env2:
            return  # Skip same environment

        cb1 = CircuitBreaker(
            environment=env1,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )
        cb2 = CircuitBreaker(
            environment=env2,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )

        # Trip circuit in env1
        for i in range(threshold):
            cb1.record_failure(float(i))

        assert cb1.state == CircuitBreakerState.OPEN
        assert cb2.state == CircuitBreakerState.CLOSED

    @settings(max_examples=100, deadline=None)
    @given(
        env1=env_strategy,
        env2=env_strategy,
        threshold=st.integers(min_value=1, max_value=5),
    )
    def test_env_isolation_circuit_keys_differ(self, env1, env2, threshold):
        """

        Circuit keys for different environments are distinct.
        """
        if env1 == env2:
            return

        cb1 = CircuitBreaker(
            environment=env1,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )
        cb2 = CircuitBreaker(
            environment=env2,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )

        assert cb1.circuit_key != cb2.circuit_key

    @settings(max_examples=100, deadline=None)
    @given(
        env1=env_strategy,
        env2=env_strategy,
        threshold=st.integers(min_value=1, max_value=5),
    )
    def test_force_close_in_one_env_doesnt_affect_other(self, env1, env2, threshold):
        """

        Force-closing a circuit in one environment doesn't affect another.
        """
        if env1 == env2:
            return

        cb1 = CircuitBreaker(
            environment=env1,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )
        cb2 = CircuitBreaker(
            environment=env2,
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )

        # Trip both circuits
        for i in range(threshold):
            cb1.record_failure(float(i))
            cb2.record_failure(float(i))

        assert cb1.state == CircuitBreakerState.OPEN
        assert cb2.state == CircuitBreakerState.OPEN

        # Force close only cb1
        cb1.force_close()

        assert cb1.state == CircuitBreakerState.CLOSED
        assert cb2.state == CircuitBreakerState.OPEN
