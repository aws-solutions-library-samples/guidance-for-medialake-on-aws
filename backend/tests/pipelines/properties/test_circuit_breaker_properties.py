"""Property-based tests for circuit breaker invariants.

CLOSED→OPEN only when failure_count >= threshold;
OPEN→HALF_OPEN after cooldown; HALF_OPEN→CLOSED on success;
backoff bounded.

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


class TestCircuitBreakerInvariants:
    """Circuit Breaker State Machine Invariants."""

    @settings(max_examples=100, deadline=None)
    @given(
        threshold=st.integers(min_value=1, max_value=10),
        failure_count=st.integers(min_value=0, max_value=20),
    )
    def test_closed_to_open_only_at_threshold(self, threshold, failure_count):
        """

        CLOSED→OPEN transition only when failure_count >= threshold.
        """
        cb = CircuitBreaker(
            environment="test",
            node_type="action",
            step_id="s1",
            threshold=threshold,
        )

        for i in range(failure_count):
            cb.record_failure(float(i))

        if failure_count >= threshold:
            assert cb.state == CircuitBreakerState.OPEN
        else:
            assert cb.state == CircuitBreakerState.CLOSED

    @settings(max_examples=100, deadline=None)
    @given(
        threshold=st.integers(min_value=1, max_value=5),
        cooldown=st.integers(min_value=1, max_value=60),
    )
    def test_open_to_half_open_after_cooldown(self, threshold, cooldown):
        """

        OPEN→HALF_OPEN after cooldown_seconds elapsed.
        """
        cb = CircuitBreaker(
            environment="test",
            node_type="action",
            step_id="s1",
            threshold=threshold,
            cooldown_seconds=cooldown,
        )

        # Trip the circuit
        for i in range(threshold):
            cb.record_failure(0.0)
        assert cb.state == CircuitBreakerState.OPEN

        # Before cooldown: still OPEN
        assert not cb.should_allow_request(float(cooldown - 0.1))
        assert cb.state == CircuitBreakerState.OPEN

        # After cooldown: transitions to HALF_OPEN
        assert cb.should_allow_request(float(cooldown + 1))
        assert cb.state == CircuitBreakerState.HALF_OPEN

    @settings(max_examples=100, deadline=None)
    @given(
        threshold=st.integers(min_value=1, max_value=5),
    )
    def test_half_open_to_closed_on_success(self, threshold):
        """

        HALF_OPEN→CLOSED on success.
        """
        cb = CircuitBreaker(
            environment="test",
            node_type="action",
            step_id="s1",
            threshold=threshold,
            cooldown_seconds=1,
        )

        # Trip to OPEN
        for i in range(threshold):
            cb.record_failure(0.0)
        assert cb.state == CircuitBreakerState.OPEN

        # Wait for cooldown → HALF_OPEN
        cb.should_allow_request(100.0)
        assert cb.state == CircuitBreakerState.HALF_OPEN

        # Success → CLOSED
        cb.record_success()
        assert cb.state == CircuitBreakerState.CLOSED
        assert cb.failure_count == 0

    @settings(max_examples=100, deadline=None)
    @given(
        threshold=st.integers(min_value=1, max_value=3),
        reopen_count=st.integers(min_value=1, max_value=5),
    )
    def test_backoff_bounded_by_max_multiplier(self, threshold, reopen_count):
        """

        Backoff multiplier is capped at max_backoff_multiplier × cooldown.
        """
        cooldown = 10
        max_mult = 16.0
        cb = CircuitBreaker(
            environment="test",
            node_type="action",
            step_id="s1",
            threshold=threshold,
            cooldown_seconds=cooldown,
            backoff_multiplier=2.0,
            max_backoff_multiplier=max_mult,
        )

        time = 0.0
        for _ in range(reopen_count):
            # Trip to OPEN
            for i in range(threshold):
                cb.record_failure(time)
            # Wait for cooldown → HALF_OPEN
            time += cb.current_cooldown + 1
            cb.should_allow_request(time)
            # Fail in HALF_OPEN → back to OPEN with increased cooldown
            cb.record_failure(time)

        assert cb.current_cooldown <= cooldown * max_mult
