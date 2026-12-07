"""Satellite-to-primary API client with SigV4 auth and circuit breaker.

Provides :func:`call_primary_api` for satellite Lambda functions to call
the primary API Gateway with automatic SigV4 request signing, circuit
breaker protection, X-Ray trace propagation, and retry with backoff.

Environment variables:
    PRIMARY_API_URL: Full URL of the primary API Gateway (e.g.
        ``https://abc123.execute-api.us-east-1.amazonaws.com/v1``).
    PRIMARY_REGION: AWS region of the primary API Gateway (e.g. ``us-east-1``).

Usage::

    from shared_utilities.satellite_client import call_primary_api, CircuitBreakerOpenError

    try:
        result = call_primary_api("POST", "/assets", {"name": "my-asset"})
    except CircuitBreakerOpenError:
        # Circuit is open — primary API unreachable
        pass

"""

from __future__ import annotations

import json
import logging
import os
import time
from enum import Enum

import requests
from botocore.awsrequest import AWSRequest
from botocore.session import Session as BotocoreSession

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_signing import sign_platform_request

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Circuit Breaker
# ---------------------------------------------------------------------------


class CircuitBreakerState(Enum):
    """State of the circuit breaker."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """Simple circuit breaker for protecting downstream calls.

    State transitions:
        CLOSED → OPEN: after ``failure_threshold`` consecutive failures.
        OPEN → HALF_OPEN: after ``reset_timeout_seconds`` have elapsed.
        HALF_OPEN → CLOSED: on the first successful call.
        HALF_OPEN → OPEN: on the first failed call.

    Args:
        failure_threshold: Consecutive failures before opening the circuit.
        reset_timeout_seconds: Seconds the circuit stays open before
            transitioning to half-open.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        reset_timeout_seconds: int = 60,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout_seconds = reset_timeout_seconds
        self._consecutive_failures: int = 0
        self._state: CircuitBreakerState = CircuitBreakerState.CLOSED
        self._last_failure_time: float | None = None

    @property
    def state(self) -> CircuitBreakerState:
        """Current circuit breaker state (accounts for timeout transitions)."""
        if self._state == CircuitBreakerState.OPEN and self._last_failure_time is not None:
            elapsed = time.monotonic() - self._last_failure_time
            if elapsed >= self.reset_timeout_seconds:
                return CircuitBreakerState.HALF_OPEN
        return self._state

    @property
    def consecutive_failures(self) -> int:
        """Number of consecutive failures recorded."""
        return self._consecutive_failures

    def record_success(self) -> None:
        """Record a successful call — reset failures and close the circuit."""
        self._consecutive_failures = 0
        self._state = CircuitBreakerState.CLOSED
        self._last_failure_time = None
        logger.debug("Circuit breaker: recorded success, state=CLOSED")

    def record_failure(self) -> None:
        """Record a failed call — increment counter, open circuit if threshold reached."""
        self._consecutive_failures += 1
        self._last_failure_time = time.monotonic()

        if self._consecutive_failures >= self.failure_threshold:
            self._state = CircuitBreakerState.OPEN
            logger.warning(
                "Circuit breaker opened",
                extra={
                    "consecutive_failures": self._consecutive_failures,
                    "threshold": self.failure_threshold,
                    "reset_timeout_seconds": self.reset_timeout_seconds,
                },
            )
        else:
            logger.debug(
                "Circuit breaker: recorded failure",
                extra={"consecutive_failures": self._consecutive_failures},
            )

    def allow_request(self) -> bool:
        """Return ``True`` if a request is allowed (CLOSED or HALF_OPEN)."""
        current = self.state
        return current in (CircuitBreakerState.CLOSED, CircuitBreakerState.HALF_OPEN)

    def check(self) -> None:
        """Raise :class:`CircuitBreakerOpenError` if the circuit is open.

        Raises:
            CircuitBreakerOpenError: When the circuit is OPEN and the reset
                timeout has not yet elapsed.
        """
        if not self.allow_request():
            raise CircuitBreakerOpenError("primary-api")


# Module-level circuit breaker instance shared across warm invocations.
_circuit_breaker = CircuitBreaker(failure_threshold=5, reset_timeout_seconds=60)

# Timeout configuration (seconds).
_CONNECT_TIMEOUT = 3
_READ_TIMEOUT = 10

# Retry configuration.
_MAX_RETRIES = 2
_RETRY_BACKOFF_SECONDS = 0.5

# HTTP status codes considered transient (eligible for retry).
_TRANSIENT_STATUS_CODES = frozenset({500, 502, 503, 504})


# ---------------------------------------------------------------------------
# SigV4 signing helper
# ---------------------------------------------------------------------------


def _sign_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: str | None,
    region: str,
) -> dict[str, str]:
    """Sign an HTTP request with SigV4 using the Lambda execution role credentials.

    Args:
        method: HTTP method.
        url: Full request URL.
        headers: Request headers (will be augmented with auth headers).
        body: Request body string (or ``None``).
        region: AWS region for the ``execute-api`` service.

    Returns:
        Updated headers dict containing SigV4 authorization headers.
    """
    session = BotocoreSession()
    credentials = session.get_credentials().get_frozen_credentials()

    aws_request = AWSRequest(method=method, url=url, headers=headers, data=body or "")
    sign_platform_request(aws_request, credentials=credentials, region=region)

    return dict(aws_request.headers)


# ---------------------------------------------------------------------------
# X-Ray trace propagation
# ---------------------------------------------------------------------------


def _get_xray_trace_header() -> str | None:
    """Read the current X-Ray trace ID from the ``_X_AMZN_TRACE_ID`` env var.

    Lambda automatically sets this environment variable for each invocation.
    """
    return os.environ.get("_X_AMZN_TRACE_ID")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def call_primary_api(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Call the primary API Gateway with SigV4 auth and circuit breaker.

    Args:
        method: HTTP method (``GET``, ``POST``, ``PUT``, ``PATCH``, ``DELETE``).
        path: URL path relative to ``PRIMARY_API_URL`` (e.g. ``/assets``).
        body: Optional JSON-serialisable request body.

    Returns:
        Parsed JSON response as a dict.

    Raises:
        CircuitBreakerOpenError: If the circuit breaker is open.
        RuntimeError: If ``PRIMARY_API_URL`` or ``PRIMARY_REGION`` env vars
            are not set.
        requests.HTTPError: On non-transient HTTP errors after retries are
            exhausted.
        requests.ConnectionError: On network errors after retries are exhausted.

    """
    primary_url = os.environ.get("PRIMARY_API_URL")
    primary_region = os.environ.get("PRIMARY_REGION")

    if not primary_url or not primary_region:
        raise RuntimeError("PRIMARY_API_URL and PRIMARY_REGION environment variables must be set")

    # Circuit breaker gate
    _circuit_breaker.check()

    # Build URL
    base = primary_url.rstrip("/")
    if path and not path.startswith("/"):
        path = "/" + path
    url = f"{base}{path}"

    # Serialise body
    body_str: str | None = None
    if body is not None:
        body_str = json.dumps(body)

    # Build headers
    headers: dict[str, str] = {"Content-Type": "application/json"}

    # X-Ray trace propagation
    trace_header = _get_xray_trace_header()
    if trace_header:
        headers["X-Amzn-Trace-Id"] = trace_header

    # SigV4 signing
    headers = _sign_request(method.upper(), url, headers, body_str, primary_region)

    # Retry loop with backoff (2 retries on transient failures)
    last_exception: Exception | None = None

    for attempt in range(_MAX_RETRIES + 1):
        try:
            response = requests.request(
                method=method.upper(),
                url=url,
                headers=headers,
                data=body_str,
                timeout=(_CONNECT_TIMEOUT, _READ_TIMEOUT),
            )

            if response.ok:
                _circuit_breaker.record_success()
                return response.json()

            # Transient failure — retry if attempts remain
            if response.status_code in _TRANSIENT_STATUS_CODES and attempt < _MAX_RETRIES:
                logger.warning(
                    "Transient error from primary API, retrying",
                    extra={
                        "status_code": response.status_code,
                        "attempt": attempt + 1,
                        "max_retries": _MAX_RETRIES,
                        "path": path,
                    },
                )
                time.sleep(_RETRY_BACKOFF_SECONDS * (attempt + 1))
                continue

            # Non-transient or final attempt — record failure
            _circuit_breaker.record_failure()
            response.raise_for_status()

        except requests.ConnectionError as exc:
            last_exception = exc
            if attempt < _MAX_RETRIES:
                logger.warning(
                    "Connection error to primary API, retrying",
                    extra={
                        "attempt": attempt + 1,
                        "max_retries": _MAX_RETRIES,
                        "path": path,
                        "error": str(exc),
                    },
                )
                time.sleep(_RETRY_BACKOFF_SECONDS * (attempt + 1))
                continue
            _circuit_breaker.record_failure()
            raise

        except requests.Timeout as exc:
            last_exception = exc
            if attempt < _MAX_RETRIES:
                logger.warning(
                    "Timeout calling primary API, retrying",
                    extra={
                        "attempt": attempt + 1,
                        "max_retries": _MAX_RETRIES,
                        "path": path,
                    },
                )
                time.sleep(_RETRY_BACKOFF_SECONDS * (attempt + 1))
                continue
            _circuit_breaker.record_failure()
            raise

    # Should not reach here, but safety net
    if last_exception:
        raise last_exception
    raise RuntimeError("Unexpected state in call_primary_api retry loop")  # pragma: no cover
