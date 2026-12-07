"""Self-contained resilience primitives for the custom authorizer bundle.

The decision-time resource-attribute fetch (a DynamoDB
read of the resource row) MUST be executed through a circuit breaker so repeated
fetch failures trip the breaker OPEN and stop hammering a degraded dependency,
rather than stalling the authorization hot path.

**Why this is a bundle-local copy, not an import.** The authorizer is a
``Code.from_asset()`` bundle and **cannot import the shared Lambda layer** (import
isolation — the exact same constraint documented in ``audit_emitter.py`` and
``avp_client.py``, which duplicate constants locally for this reason). So this
module vendors a minimal copy of ``shared_utilities.resilience.CircuitBreaker`` +
``CircuitBreakerConfig`` + ``CircuitState`` and a local ``CircuitBreakerOpenError``
(mirroring ``shared_utilities.exceptions.CircuitBreakerOpenError``). The public
API is kept byte-for-byte compatible with the layer primitive
(``.call(func, *args, **kwargs)``; ``failure_threshold`` /
``recovery_timeout_seconds`` / ``half_open_requests``; lazy OPEN -> HALF_OPEN
transition on ``state``) so a future reconciliation (folding these back into the
layer once the bundle can import it) is trivial.

The breaker is intended to be instantiated at **module scope** by its consumer
(the resolver) so its state persists across warm Lambda invocations — mirroring
the shared ``satellite_client`` module-singleton pattern.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, TypeVar

T = TypeVar("T")


class CircuitBreakerOpenError(Exception):
    """Circuit breaker is OPEN for a downstream service.

    Bundle-local mirror of ``shared_utilities.exceptions.CircuitBreakerOpenError``
    (which is a 503 ``MediaLakeError`` in the layer). The authorizer cannot import
    the layer, and at the edge an open breaker on a resource-attribute fetch maps
    to a fail-closed ``Decision.DENY`` (never a surfaced 503), so a plain
    ``Exception`` carrying the service name is sufficient here.
    """

    def __init__(self, service_name: str) -> None:
        super().__init__(f"Service temporarily unavailable: {service_name}")
        self.service_name = service_name


class CircuitState(Enum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreakerConfig:
    """Configuration for circuit breaker behavior.

    Mirrors ``shared_utilities.resilience.CircuitBreakerConfig``.

    Attributes:
        failure_threshold: Consecutive failures before opening the circuit.
        recovery_timeout_seconds: Time to wait (OPEN) before probing recovery.
        half_open_requests: Successful probes needed to close the circuit.
    """

    failure_threshold: int = 5
    recovery_timeout_seconds: int = 30
    half_open_requests: int = 3


class CircuitBreaker:
    """Circuit breaker for preventing cascading failures.

    Bundle-local copy of ``shared_utilities.resilience.CircuitBreaker``. State
    transitions:

        CLOSED -> OPEN: After ``failure_threshold`` consecutive failures
        OPEN -> HALF_OPEN: After ``recovery_timeout_seconds`` elapses
        HALF_OPEN -> CLOSED: After ``half_open_requests`` successes
        HALF_OPEN -> OPEN: On any failure

    Example::

        breaker = CircuitBreaker("resource-attr-fetch", CircuitBreakerConfig())
        row = breaker.call(table.get_item, Key={...})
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
        """Current circuit state, applying timeout-based OPEN -> HALF_OPEN."""
        if (
            self._state == CircuitState.OPEN
            and time.time() - self._last_failure_time > self.config.recovery_timeout_seconds
        ):
            self._state = CircuitState.HALF_OPEN
            self._half_open_successes = 0
        return self._state

    def call(self, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Execute a function through the circuit breaker.

        Raises:
            CircuitBreakerOpenError: If the circuit is OPEN.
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
        """Handle a successful call."""
        if self._state == CircuitState.HALF_OPEN:
            self._half_open_successes += 1
            if self._half_open_successes >= self.config.half_open_requests:
                self._state = CircuitState.CLOSED
                self._failure_count = 0
        else:
            self._failure_count = 0

    def _on_failure(self) -> None:
        """Handle a failed call."""
        self._failure_count += 1
        self._last_failure_time = time.time()

        if (
            self._state == CircuitState.HALF_OPEN
            or self._failure_count >= self.config.failure_threshold
        ):
            self._state = CircuitState.OPEN
