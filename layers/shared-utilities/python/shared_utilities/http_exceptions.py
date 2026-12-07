"""HTTP client exceptions for the shared-utilities layer.

All exceptions inherit from MediaLakeError so they are automatically
caught by register_exception_handlers() and mapped to appropriate
HTTP responses at the API boundary.

Exception hierarchy::

    MediaLakeError
    └── HttpClientError           (base — 502 UPSTREAM_ERROR)
        ├── HttpNetworkError      (502 UPSTREAM_NETWORK_ERROR)
        ├── HttpBadRequestError   (500 UPSTREAM_BAD_REQUEST)
        ├── HttpUnauthorizedError (502 UPSTREAM_UNAUTHORIZED)
        ├── HttpNotFoundError     (502 UPSTREAM_NOT_FOUND)
        ├── HttpConflictError     (502 UPSTREAM_CONFLICT)
        ├── HttpTooManyRequestsError (502 UPSTREAM_RATE_LIMITED)
        ├── HttpServerError       (502 UPSTREAM_SERVER_ERROR)
        ├── HttpTimeoutError      (504 UPSTREAM_TIMEOUT)
        └── HttpUnexpectedError   (500 UPSTREAM_UNEXPECTED_ERROR)

Usage::

    from shared_utilities.http_exceptions import HttpClientError, HttpNotFoundError

    try:
        response = client.get("/items/123")
    except HttpNotFoundError:
        raise NotFoundError("Item 123 not found")
    except HttpClientError:
        # All other upstream errors → 502 via exception handler
        raise
"""

from __future__ import annotations

from shared_utilities.exceptions import MediaLakeError


class HttpClientError(MediaLakeError):
    """Base for all outbound HTTP call failures.

    Inherits ``message``, ``error_code``, ``status_code`` from
    :class:`MediaLakeError`.  Adds upstream response context for
    diagnostics and structured logging.

    Attributes:
        upstream_status_code: HTTP status code from the upstream service (None for network errors).
        response_body: Raw response body from the upstream service.
        response_headers: Response headers from the upstream service.
        endpoint: The URL that was called.
        service_name: Logical name of the upstream service.
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "UPSTREAM_ERROR",
        status_code: int = 502,
        upstream_status_code: int | None = None,
        response_body: str | None = None,
        response_headers: dict[str, str] | None = None,
        endpoint: str = "",
        service_name: str = "",
    ) -> None:
        super().__init__(message, error_code=error_code, status_code=status_code)
        self.upstream_status_code = upstream_status_code
        self.response_body = response_body
        self.response_headers = response_headers
        self.endpoint = endpoint
        self.service_name = service_name

    def __str__(self) -> str:
        parts: list[str] = []
        if self.service_name:
            parts.append(f"[{self.service_name}]")
        if self.endpoint:
            parts.append(self.endpoint)
        if self.upstream_status_code is not None:
            parts.append(f"(HTTP {self.upstream_status_code})")
        parts.append(self.message)
        return " ".join(parts)


class HttpNetworkError(HttpClientError):
    """Connection refused, DNS failure, socket timeout — no response received."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_NETWORK_ERROR",
            status_code=502,
            **kwargs,
        )


class HttpBadRequestError(HttpClientError):
    """HTTP 400 from upstream — our request was malformed (indicates a bug)."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_BAD_REQUEST",
            status_code=500,
            **kwargs,
        )


class HttpUnauthorizedError(HttpClientError):
    """HTTP 401/403 from upstream — credentials invalid or insufficient."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_UNAUTHORIZED",
            status_code=502,
            **kwargs,
        )


class HttpNotFoundError(HttpClientError):
    """HTTP 404 from upstream — resource not found."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_NOT_FOUND",
            status_code=502,
            **kwargs,
        )


class HttpConflictError(HttpClientError):
    """HTTP 409 from upstream — resource conflict."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_CONFLICT",
            status_code=502,
            **kwargs,
        )


class HttpTooManyRequestsError(HttpClientError):
    """HTTP 429 from upstream — rate limited.

    Attributes:
        retry_after: Seconds until the upstream allows retries (from Retry-After header).
    """

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        **kwargs,
    ) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_RATE_LIMITED",
            status_code=502,
            **kwargs,
        )
        self.retry_after = retry_after


class HttpServerError(HttpClientError):
    """HTTP 5xx from upstream — server error."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_SERVER_ERROR",
            status_code=502,
            **kwargs,
        )


class HttpTimeoutError(HttpClientError):
    """Request timed out waiting for upstream response."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_TIMEOUT",
            status_code=504,
            **kwargs,
        )


class HttpUnexpectedError(HttpClientError):
    """Unexpected HTTP status code from upstream — catch-all."""

    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(
            message,
            error_code="UPSTREAM_UNEXPECTED_ERROR",
            status_code=500,
            **kwargs,
        )


# ---------------------------------------------------------------------------
# Status code → exception class mapping
# ---------------------------------------------------------------------------

_STATUS_TO_EXCEPTION: dict[int, type[HttpClientError]] = {
    400: HttpBadRequestError,
    401: HttpUnauthorizedError,
    403: HttpUnauthorizedError,
    404: HttpNotFoundError,
    409: HttpConflictError,
    429: HttpTooManyRequestsError,
}


def classify_status_code(status_code: int, **kwargs) -> HttpClientError:
    """Map an HTTP status code to the appropriate exception class.

    Args:
        status_code: The HTTP status code from the upstream response.
        **kwargs: Additional keyword arguments forwarded to the exception
            constructor (``message``, ``upstream_status_code``, ``endpoint``,
            ``service_name``, ``response_body``, ``response_headers``).

    Returns:
        An instance of the most specific ``HttpClientError`` subclass.
    """
    kwargs.setdefault("upstream_status_code", status_code)

    exc_class = _STATUS_TO_EXCEPTION.get(status_code)
    if exc_class is not None:
        return exc_class(**kwargs)

    if 500 <= status_code < 600:
        return HttpServerError(**kwargs)

    return HttpUnexpectedError(**kwargs)
