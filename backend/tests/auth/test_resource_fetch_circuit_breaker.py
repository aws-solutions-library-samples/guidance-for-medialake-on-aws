"""The bundle-vendored CircuitBreaker state machine.

The resource-attribute fetch is executed through a circuit breaker so repeated
fetch failures trip it OPEN and stop hammering a degraded dependency
(``resilience.CircuitBreaker``, a self-contained copy of the shared-layer
primitive the authorizer bundle cannot import). The handler behavioral suite
only exercises the trip-to-OPEN edge; this suite locks the FULL state machine —
the recovery (OPEN -> HALF_OPEN), the close-after-N-successes, the reopen-on-
failure-while-probing, and ``reset()`` — none of which were covered before.

Pure stdlib module: import the bundle-local ``resilience`` directly (no leaf
stubs needed) after putting the authorizer bundle root on ``sys.path``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from resilience import (  # noqa: E402
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitBreakerOpenError,
    CircuitState,
)


def _breaker(**overrides) -> CircuitBreaker:
    cfg = CircuitBreakerConfig(
        failure_threshold=overrides.get("failure_threshold", 3),
        recovery_timeout_seconds=overrides.get("recovery_timeout_seconds", 15),
        half_open_requests=overrides.get("half_open_requests", 2),
    )
    return CircuitBreaker("test-breaker", cfg)


def _boom():
    raise RuntimeError("downstream failed")


# ---------------------------------------------------------------------------
# CLOSED behavior + trip to OPEN
# ---------------------------------------------------------------------------


class TestClosedAndTripping:
    def test_closed_passes_through_result(self):
        b = _breaker()
        assert b.state == CircuitState.CLOSED
        assert b.call(lambda x: x + 1, 41) == 42

    def test_success_resets_failure_count(self):
        b = _breaker(failure_threshold=3)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        # A success in CLOSED clears the accrued failures...
        assert b.call(lambda: "ok") == "ok"
        # ...so it now takes a fresh full threshold to open.
        for _ in range(2):
            with pytest.raises(RuntimeError):
                b.call(_boom)
        assert b.state == CircuitState.CLOSED

    def test_opens_after_threshold_consecutive_failures(self):
        b = _breaker(failure_threshold=3)
        for _ in range(3):
            with pytest.raises(RuntimeError):
                b.call(_boom)
        assert b.state == CircuitState.OPEN

    def test_open_blocks_calls_without_invoking_func(self):
        b = _breaker(failure_threshold=1)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        assert b.state == CircuitState.OPEN

        called = {"n": 0}

        def _tracked():
            called["n"] += 1
            return "should-not-run"

        with pytest.raises(CircuitBreakerOpenError) as exc:
            b.call(_tracked)
        assert called["n"] == 0  # OPEN short-circuits before the func runs
        assert exc.value.service_name == "test-breaker"


# ---------------------------------------------------------------------------
# OPEN -> HALF_OPEN recovery, and the two exits from HALF_OPEN
# ---------------------------------------------------------------------------


class TestRecoveryAndHalfOpen:
    def test_open_transitions_to_half_open_after_recovery_timeout(self):
        b = _breaker(failure_threshold=1, recovery_timeout_seconds=15)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        assert b.state == CircuitState.OPEN
        # Simulate the recovery window elapsing (no wall-clock sleep): rewind the
        # last-failure timestamp past the recovery timeout.
        b._last_failure_time -= 100
        assert b.state == CircuitState.HALF_OPEN  # lazy transition on read

    def test_half_open_closes_after_required_successes(self):
        b = _breaker(failure_threshold=1, half_open_requests=2)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        b._last_failure_time -= 100  # force OPEN -> HALF_OPEN
        assert b.state == CircuitState.HALF_OPEN

        assert b.call(lambda: "probe-1") == "probe-1"
        assert b.state == CircuitState.HALF_OPEN  # one more success needed
        assert b.call(lambda: "probe-2") == "probe-2"
        assert b.state == CircuitState.CLOSED  # closed after half_open_requests

    def test_half_open_reopens_on_a_single_failure(self):
        b = _breaker(failure_threshold=1, half_open_requests=2)
        with pytest.raises(RuntimeError):
            b.call(_boom)
        b._last_failure_time -= 100
        assert b.state == CircuitState.HALF_OPEN
        # A failure while probing snaps it straight back OPEN.
        with pytest.raises(RuntimeError):
            b.call(_boom)
        assert b.state == CircuitState.OPEN


# ---------------------------------------------------------------------------
# reset()
# ---------------------------------------------------------------------------


class TestReset:
    def test_reset_returns_to_closed_and_forgets_failures(self):
        b = _breaker(failure_threshold=2)
        for _ in range(2):
            with pytest.raises(RuntimeError):
                b.call(_boom)
        assert b.state == CircuitState.OPEN
        b.reset()
        assert b.state == CircuitState.CLOSED
        # Post-reset it accepts calls again and needs a fresh threshold to open.
        assert b.call(lambda: "ok") == "ok"
