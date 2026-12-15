"""Shared HTTP client with retry, backoff, and Lambda time awareness.

Integrates with :mod:`shared_utilities.request_context` for correlation
ID propagation and :mod:`shared_utilities.observability` for metrics
emission.

Designed for **module-level instantiation** so that ``requests.Session``
connection pools survive across warm Lambda invocations::

    from shared_utilities.http_client import HttpClient, HttpClientConfig

    client = HttpClient(
        config=HttpClientConfig(
            service_name="ai-model-service",
            base_url=get_env("AI_SERVICE_URL", required=True),
        ),
    )

Usage in a route::

    @app.get("/analysis/<asset_id>")
    def get_analysis(asset_id: str):
        response = client.get(f"/analyze/{asset_id}")
        return json_response(response.json())
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from shared_utilities.http_exceptions import (
    HttpClientError,
    HttpNetworkError,
    HttpTimeoutError,
    HttpTooManyRequestsError,
    classify_status_code,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Security — header / URL sanitisation for logging
# ---------------------------------------------------------------------------

_SENSITIVE_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-amz-security-token",
        "cookie",
        "set-cookie",
        # The caller proof: a presigned STS request, a bearer credential until it expires.
        "x-ml-caller-proof",
        # The signed identity proof: a bearer credential for its lifetime.
        "x-ml-identity-proof",
    }
)

_SENSITIVE_URL_PARAMS = re.compile(
    r"(token|key|secret|password|credential|sig|signature)=[^&]+",
    re.IGNORECASE,
)


def _sanitize_headers(headers: dict[str, str]) -> dict[str, str]:
    """Remove sensitive headers for logging."""
    return {
        k: "***REDACTED***" if k.lower() in _SENSITIVE_HEADERS else v for k, v in headers.items()
    }


def _sanitize_url(url: str) -> str:
    """Mask sensitive query parameters in URLs for logging."""
    return _SENSITIVE_URL_PARAMS.sub(r"\1=***", url)


# ---------------------------------------------------------------------------
# RetryPolicy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetryPolicy:
    """Controls retry behaviour for HTTP requests.

    Attributes:
        max_attempts: Total attempts including the initial request.
        base_delay_seconds: Starting delay for exponential backoff.
        max_delay_seconds: Upper bound on backoff delay.
        jitter: Whether to apply full jitter to backoff.
        retryable_status_codes: HTTP status codes that trigger a retry.
        retryable_methods: HTTP methods safe to retry.
        min_remaining_ms_for_retry: Minimum Lambda time remaining to attempt
            a retry.  Set to ``0`` to disable the check.
    """

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 10.0
    jitter: bool = True
    retryable_status_codes: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    retryable_methods: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
    min_remaining_ms_for_retry: int = 5000

    # -- Pre-built policies ---------------------------------------------------

    @classmethod
    def no_retry(cls) -> RetryPolicy:
        """Single attempt, no retries."""
        return cls(max_attempts=1)

    @classmethod
    def aggressive(cls) -> RetryPolicy:
        """Five attempts with short initial delay."""
        return cls(max_attempts=5, base_delay_seconds=0.25)

    @classmethod
    def conservative(cls) -> RetryPolicy:
        """Two attempts with longer backoff."""
        return cls(max_attempts=2, base_delay_seconds=1.0, max_delay_seconds=5.0)

    @classmethod
    def background(cls) -> RetryPolicy:
        """For SQS / EventBridge handlers — fail fast, let the platform retry."""
        return cls(
            max_attempts=2,
            base_delay_seconds=0.5,
            max_delay_seconds=3.0,
            min_remaining_ms_for_retry=10_000,
        )


# Pre-built module-level constants
RETRY_DISABLED: RetryPolicy = RetryPolicy.no_retry()
RETRY_AGGRESSIVE: RetryPolicy = RetryPolicy.aggressive()
RETRY_CONSERVATIVE: RetryPolicy = RetryPolicy.conservative()
RETRY_BACKGROUND: RetryPolicy = RetryPolicy.background()

# ---------------------------------------------------------------------------
# HttpClientConfig
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HttpClientConfig:
    """Configuration for an :class:`HttpClient` instance.

    Attributes:
        service_name: Logical name for the upstream service (used in logs
            and metrics).
        base_url: Base URL prepended to all request paths.
        timeout_seconds: Default request timeout in seconds.
        default_headers: Headers merged into every request.
        retry_policy: Default retry policy for all requests.
        propagate_context: Whether to auto-inject correlation headers from
            :class:`~shared_utilities.request_context.RequestContext`.
        pool_connections: Number of connection pools to cache.
        pool_maxsize: Maximum connections in each pool.
        follow_redirects: Whether ``requests`` follows 3xx responses. With
            ``False`` a 3xx is not followed and is raised as an error like any
            other non-2xx status, so a caller that must only reach the host it
            was given (an SSRF-checked URL) cannot be bounced elsewhere.
    """

    service_name: str
    base_url: str = ""
    timeout_seconds: int = 10
    default_headers: dict[str, str] = field(default_factory=dict)
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    propagate_context: bool = True
    pool_connections: int = 10
    pool_maxsize: int = 50
    follow_redirects: bool = True


# ---------------------------------------------------------------------------
# HttpResponse
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    """Thin wrapper around ``requests.Response`` with convenience methods.

    Attributes:
        status_code: HTTP status code.
        headers: Response headers dict.
        body: Raw response body string.
        elapsed_ms: Request duration in milliseconds (including retries).
        attempts: Number of attempts made.
    """

    status_code: int
    headers: dict[str, str]
    body: str
    elapsed_ms: float
    attempts: int
    _raw: requests.Response | None = field(default=None, repr=False)

    def json(self) -> Any:
        """Parse body as JSON.

        Raises:
            ValueError: If the body is not valid JSON.
        """
        return json.loads(self.body)

    @property
    def ok(self) -> bool:
        """``True`` if status code is 2xx."""
        return 200 <= self.status_code < 300

    @classmethod
    def from_requests_response(
        cls,
        response: requests.Response,
        elapsed_ms: float,
        attempts: int,
    ) -> HttpResponse:
        """Create from a :class:`requests.Response`."""
        return cls(
            status_code=response.status_code,
            headers=dict(response.headers),
            body=response.text,
            elapsed_ms=elapsed_ms,
            attempts=attempts,
            _raw=response,
        )


# ---------------------------------------------------------------------------
# HttpClient
# ---------------------------------------------------------------------------


class HttpClient:
    """HTTP client with retry, observability, and Lambda-aware timeouts.

    Designed for **module-level instantiation** to enable connection pooling
    across warm Lambda invocations.  Reads
    :class:`~shared_utilities.request_context.RequestContext` at *call time*
    for correlation header injection.

    Args:
        config: Client configuration.
        metrics: Optional Powertools ``Metrics`` instance for business metrics.
        tracer: Optional Powertools ``Tracer`` instance for X-Ray subsegments.
        lambda_context: Optional Lambda context for timeout awareness.
    """

    def __init__(
        self,
        config: HttpClientConfig,
        metrics: Any | None = None,
        tracer: Any | None = None,
        lambda_context: Any | None = None,
    ) -> None:
        self._config = config
        self._metrics = metrics
        self._tracer = tracer
        self._lambda_context = lambda_context

        self._session = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=config.pool_connections,
            pool_maxsize=config.pool_maxsize,
        )
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

        # Warn about insecure base URL
        if config.base_url and config.base_url.startswith("http://"):
            logger.warning(
                "HttpClient configured with insecure base URL",
                extra={
                    "service": config.service_name,
                    "base_url": config.base_url,
                },
            )

    # -- Lambda context -------------------------------------------------------

    def set_lambda_context(self, context: Any) -> None:
        """Update Lambda context — call from handler to enable timeout awareness.

        Args:
            context: The Lambda ``context`` object from the handler invocation.
        """
        self._lambda_context = context

    # -- Public HTTP methods --------------------------------------------------

    def get(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Send a GET request."""
        return self.request(
            "GET",
            path,
            params=params,
            headers=headers,
            timeout=timeout,
            retry_policy=retry_policy,
        )

    def post(
        self,
        path: str,
        *,
        json_body: Any | None = None,
        data: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Send a POST request."""
        return self.request(
            "POST",
            path,
            json_body=json_body,
            data=data,
            headers=headers,
            timeout=timeout,
            retry_policy=retry_policy,
        )

    def put(
        self,
        path: str,
        *,
        json_body: Any | None = None,
        data: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Send a PUT request."""
        return self.request(
            "PUT",
            path,
            json_body=json_body,
            data=data,
            headers=headers,
            timeout=timeout,
            retry_policy=retry_policy,
        )

    def patch(
        self,
        path: str,
        *,
        json_body: Any | None = None,
        data: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Send a PATCH request."""
        return self.request(
            "PATCH",
            path,
            json_body=json_body,
            data=data,
            headers=headers,
            timeout=timeout,
            retry_policy=retry_policy,
        )

    def delete(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Send a DELETE request."""
        return self.request(
            "DELETE",
            path,
            headers=headers,
            timeout=timeout,
            retry_policy=retry_policy,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: Any | None = None,
        data: bytes | str | None = None,
        timeout: int | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> HttpResponse:
        """Execute an HTTP request with retry, observability, and context propagation.

        Args:
            method: HTTP method (``GET``, ``POST``, etc.).
            path: URL path appended to ``base_url``.
            headers: Extra headers merged on top of defaults and context headers.
            params: Query parameters.
            json_body: JSON-serialisable body (sets ``Content-Type: application/json``).
            data: Raw body bytes or string.
            timeout: Per-request timeout override (seconds).
            retry_policy: Per-request retry policy override.

        Returns:
            An :class:`HttpResponse` wrapping the upstream response.

        Raises:
            HttpNetworkError: Connection or socket-level failure.
            HttpTimeoutError: Request timed out or Lambda has insufficient time.
            HttpBadRequestError: Upstream returned 400.
            HttpUnauthorizedError: Upstream returned 401/403.
            HttpNotFoundError: Upstream returned 404.
            HttpConflictError: Upstream returned 409.
            HttpTooManyRequestsError: Upstream returned 429.
            HttpServerError: Upstream returned 5xx.
            HttpUnexpectedError: Any other non-2xx status.
        """
        url = self._build_url(path)
        merged_headers = self._build_headers(headers)
        effective_timeout = timeout or self._config.timeout_seconds
        effective_policy = retry_policy or self._config.retry_policy

        kwargs: dict[str, Any] = {
            "headers": merged_headers,
            "timeout": effective_timeout,
            "allow_redirects": self._config.follow_redirects,
        }
        if params is not None:
            kwargs["params"] = params
        if json_body is not None:
            kwargs["json"] = json_body
        if data is not None:
            kwargs["data"] = data

        start = time.perf_counter()
        response = self._execute_with_retry(
            method.upper(),
            url,
            retry_policy=effective_policy,
            **kwargs,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000

        # Emit latency metric
        self._emit_metric("HttpRequestLatency", elapsed_ms, unit="Milliseconds")

        return HttpResponse.from_requests_response(response, elapsed_ms, response._attempt_count)  # type: ignore[attr-defined]

    def close(self) -> None:
        """Close the underlying session and release connection pools."""
        self._session.close()

    # -- Internal helpers -----------------------------------------------------

    def _build_url(self, path: str) -> str:
        """Join ``base_url`` and ``path``, avoiding double slashes."""
        base = self._config.base_url.rstrip("/")
        if not path:
            return base or "/"
        if not path.startswith("/"):
            path = "/" + path
        return f"{base}{path}" if base else path

    def _build_headers(self, extra_headers: dict[str, str] | None) -> dict[str, str]:
        """Merge default headers, context headers, and per-request headers."""
        headers: dict[str, str] = {**self._config.default_headers}

        if self._config.propagate_context:
            self._inject_context_headers(headers)

        if extra_headers:
            headers.update(extra_headers)

        return headers

    def _inject_context_headers(self, headers: dict[str, str]) -> None:
        """Read :class:`RequestContext` and inject correlation headers.

        Uses ``setdefault`` so that explicitly-passed headers take precedence.
        Fails silently if the context module is unavailable.
        """
        try:
            from shared_utilities.request_context import get_request_context

            ctx = get_request_context()
            if ctx.correlation_id:
                headers.setdefault("X-Correlation-Id", ctx.correlation_id)
            if ctx.request_id:
                headers.setdefault("X-Request-Id", ctx.request_id)
            if ctx.tenant_id:
                headers.setdefault("X-Tenant-Id", ctx.tenant_id)
        except Exception:
            pass  # Context not available — skip silently

    def _execute_with_retry(
        self,
        method: str,
        url: str,
        *,
        retry_policy: RetryPolicy,
        **kwargs: Any,
    ) -> requests.Response:
        """Core retry loop with exponential backoff and Lambda time awareness.

        Attaches ``_attempt_count`` to the returned response for callers.
        """
        sanitized_url = _sanitize_url(url)
        last_exception: Exception | None = None

        for attempt in range(1, retry_policy.max_attempts + 1):
            # Check Lambda remaining time before each attempt (except the first)
            if attempt > 1 and not self._has_sufficient_time(retry_policy):
                logger.warning(
                    "Aborting retry — insufficient Lambda time remaining",
                    extra={
                        "service": self._config.service_name,
                        "method": method,
                        "url": sanitized_url,
                        "attempt": attempt,
                    },
                )
                if last_exception is not None:
                    raise last_exception
                raise HttpTimeoutError(
                    f"Insufficient Lambda time remaining to retry {method} {sanitized_url}",
                    endpoint=url,
                    service_name=self._config.service_name,
                )

            request_start = time.perf_counter()
            try:
                response = self._session.request(method, url, **kwargs)
                duration_ms = (time.perf_counter() - request_start) * 1000

                # Emit per-attempt metrics
                self._emit_metric(
                    "HttpRequestCount",
                    1,
                    dimensions={"ServiceName": self._config.service_name, "Method": method},
                )

                # Structured log for every attempt
                logger.info(
                    "HTTP request completed",
                    extra={
                        "http_service": self._config.service_name,
                        "http_method": method,
                        "http_url": sanitized_url,
                        "http_status": response.status_code,
                        "http_attempt": attempt,
                        "http_duration_ms": round(duration_ms, 2),
                    },
                )

                # ``response.ok`` holds below 400, so an unfollowed redirect would
                # otherwise come back as a success.
                if response.ok and (self._config.follow_redirects or response.status_code < 300):
                    response._attempt_count = attempt  # type: ignore[attr-defined]
                    return response

                # Retryable?
                is_retryable_status = response.status_code in retry_policy.retryable_status_codes
                is_retryable_method = method.upper() in retry_policy.retryable_methods
                has_more_attempts = attempt < retry_policy.max_attempts

                if (
                    is_retryable_status
                    and is_retryable_method
                    and has_more_attempts
                    and self._has_sufficient_time(retry_policy)
                ):
                    delay = self._get_retry_delay(attempt, retry_policy, response)
                    self._emit_metric(
                        "HttpRetryCount",
                        1,
                        dimensions={"ServiceName": self._config.service_name},
                    )
                    logger.info(
                        "Retrying HTTP request",
                        extra={
                            "http_service": self._config.service_name,
                            "http_method": method,
                            "http_url": sanitized_url,
                            "http_status": response.status_code,
                            "http_attempt": attempt,
                            "http_retry_delay_s": round(delay, 3),
                        },
                    )
                    time.sleep(delay)
                    continue

                # Non-retryable error or final attempt
                self._emit_metric(
                    "HttpErrorCount",
                    1,
                    dimensions={
                        "ServiceName": self._config.service_name,
                        "ErrorType": type(
                            classify_status_code(
                                response.status_code,
                                message="probe",
                            )
                        ).__name__,
                    },
                )
                self._classify_and_raise(response, url, attempt)

            except HttpClientError:
                # Re-raise our own exceptions as-is
                raise

            except requests.Timeout as exc:
                duration_ms = (time.perf_counter() - request_start) * 1000
                logger.warning(
                    "HTTP request timed out",
                    extra={
                        "http_service": self._config.service_name,
                        "http_method": method,
                        "http_url": sanitized_url,
                        "http_attempt": attempt,
                        "http_duration_ms": round(duration_ms, 2),
                    },
                )
                last_exception = HttpTimeoutError(
                    f"Request timed out: {method} {sanitized_url}",
                    endpoint=url,
                    service_name=self._config.service_name,
                )
                if attempt < retry_policy.max_attempts and self._has_sufficient_time(retry_policy):
                    delay = self._calculate_delay(attempt, retry_policy)
                    self._emit_metric(
                        "HttpRetryCount",
                        1,
                        dimensions={"ServiceName": self._config.service_name},
                    )
                    time.sleep(delay)
                    continue
                self._emit_metric(
                    "HttpErrorCount",
                    1,
                    dimensions={
                        "ServiceName": self._config.service_name,
                        "ErrorType": "HttpTimeoutError",
                    },
                )
                raise last_exception from exc

            except requests.ConnectionError as exc:
                duration_ms = (time.perf_counter() - request_start) * 1000
                logger.warning(
                    "HTTP connection error",
                    extra={
                        "http_service": self._config.service_name,
                        "http_method": method,
                        "http_url": sanitized_url,
                        "http_attempt": attempt,
                        "http_duration_ms": round(duration_ms, 2),
                        "http_error": str(exc),
                    },
                )
                last_exception = HttpNetworkError(
                    f"Connection error: {method} {sanitized_url}",
                    endpoint=url,
                    service_name=self._config.service_name,
                )
                if attempt < retry_policy.max_attempts and self._has_sufficient_time(retry_policy):
                    delay = self._calculate_delay(attempt, retry_policy)
                    self._emit_metric(
                        "HttpRetryCount",
                        1,
                        dimensions={"ServiceName": self._config.service_name},
                    )
                    time.sleep(delay)
                    continue
                self._emit_metric(
                    "HttpErrorCount",
                    1,
                    dimensions={
                        "ServiceName": self._config.service_name,
                        "ErrorType": "HttpNetworkError",
                    },
                )
                raise last_exception from exc

        # Should not reach here, but be safe
        raise HttpNetworkError(  # pragma: no cover
            f"All {retry_policy.max_attempts} attempts exhausted: {method} {sanitized_url}",
            endpoint=url,
            service_name=self._config.service_name,
        )

    def _calculate_delay(self, attempt: int, policy: RetryPolicy) -> float:
        """Calculate delay with exponential backoff and full jitter.

        Formula: ``sleep = random_between(0, min(max_delay, base * 2^attempt))``

        Uses zero-indexed *attempt* where ``1`` = first retry.

        Args:
            attempt: One-indexed attempt number (1 = first request, 2 = first retry).
            policy: Active retry policy.

        Returns:
            Delay in seconds.
        """
        # attempt-1 so first retry (attempt=1) gets base_delay * 2^0
        exponential = min(
            policy.max_delay_seconds,
            policy.base_delay_seconds * (2 ** (attempt - 1)),
        )
        if policy.jitter:
            return random.uniform(0, exponential)
        return exponential

    def _get_retry_delay(
        self,
        attempt: int,
        policy: RetryPolicy,
        response: requests.Response | None,
    ) -> float:
        """Get retry delay, respecting ``Retry-After`` header for 429s.

        Args:
            attempt: Current attempt number (one-indexed).
            policy: Active retry policy.
            response: The upstream response (may be ``None`` for network errors).

        Returns:
            Delay in seconds.
        """
        if response is not None and response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    delay = float(retry_after)
                    return min(delay, policy.max_delay_seconds)
                except ValueError:
                    pass  # Fall through to calculated backoff

        return self._calculate_delay(attempt, policy)

    def _has_sufficient_time(self, policy: RetryPolicy) -> bool:
        """Check if Lambda has enough remaining execution time for a retry.

        Returns ``True`` if no Lambda context is set (not running in Lambda,
        or context not provided).
        """
        if self._lambda_context is None:
            return True
        try:
            remaining_ms = self._lambda_context.get_remaining_time_in_millis()
            return remaining_ms > policy.min_remaining_ms_for_retry
        except Exception:
            return True  # Can't determine — allow retry

    def _classify_and_raise(
        self,
        response: requests.Response,
        endpoint: str,
        attempt_count: int,
    ) -> None:
        """Map an HTTP error response to a typed exception and raise it.

        For 429 responses, the ``Retry-After`` header value is attached to
        the :class:`~shared_utilities.http_exceptions.HttpTooManyRequestsError`.
        """
        # Safely read response body for diagnostics
        try:
            response_body = response.text[:2000]  # Cap body size for safety
        except Exception:
            response_body = None

        common_kwargs: dict[str, Any] = {
            "message": (
                f"Upstream {self._config.service_name} returned HTTP "
                f"{response.status_code} for {_sanitize_url(endpoint)}"
            ),
            "upstream_status_code": response.status_code,
            "response_body": response_body,
            "response_headers": dict(response.headers),
            "endpoint": endpoint,
            "service_name": self._config.service_name,
        }

        # Special handling for 429 — attach retry_after
        if response.status_code == 429:
            retry_after = self._handle_retry_after(response)
            raise HttpTooManyRequestsError(retry_after=retry_after, **common_kwargs)

        raise classify_status_code(response.status_code, **common_kwargs)

    def _handle_retry_after(self, response: requests.Response) -> float | None:
        """Extract ``Retry-After`` header value as seconds."""
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return float(retry_after)
            except ValueError:
                return None
        return None

    # -- Metrics helpers ------------------------------------------------------

    def _emit_metric(
        self,
        name: str,
        value: float,
        unit: str = "Count",
        dimensions: dict[str, str] | None = None,
    ) -> None:
        """Try to emit a metric via observability module.

        Fails silently if Powertools Metrics is not available.
        """
        if self._metrics is None:
            return
        try:
            from aws_lambda_powertools.metrics import MetricUnit

            from shared_utilities.observability import emit_business_metric

            unit_map: dict[str, MetricUnit] = {
                "Count": MetricUnit.Count,
                "Milliseconds": MetricUnit.Milliseconds,
            }
            emit_business_metric(
                self._metrics,
                name,
                value=value,
                unit=unit_map.get(unit, MetricUnit.Count),
                dimensions=dimensions,
            )
        except Exception:
            pass  # Metrics not available — skip silently
