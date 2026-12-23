"""Exception hierarchy for Media Lake Lambda functions.

Provides a consistent set of exceptions that map to HTTP status codes.
Used by exception_handlers.py to automatically convert exceptions to
proper API Gateway responses.

Usage:
    from shared_utilities.exceptions import NotFoundError, ForbiddenError

    if not item:
        raise NotFoundError(f"Asset {asset_id} not found")
"""

from __future__ import annotations

from typing import Any


class MediaLakeError(Exception):
    """Base exception for all Media Lake errors.

    Attributes:
        message: Human-readable error message.
        error_code: Machine-readable error code for API responses.
        status_code: HTTP status code.
        field: Optional field name for validation errors.
        details: Optional structured contract payload forwarded on the wire
            (e.g. DUPLICATE_REVIEW existing ids, LIMIT_EXCEEDED limits), or a list of
            ``{field, message}`` entries.
            Raisers own the content — never place secrets here.
    """

    def __init__(
        self,
        message: str,
        error_code: str = "INTERNAL_ERROR",
        status_code: int = 500,
        field: str | None = None,
        details: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> None:
        self.message = message
        self.error_code = error_code
        self.status_code = status_code
        self.field = field
        self.details = details or {}
        super().__init__(self.message)


class ValidationError(MediaLakeError):
    """Input validation failed (400)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, error_code="VALIDATION_ERROR", status_code=400, field=field)


class NotFoundError(MediaLakeError):
    """Resource not found (404)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="NOT_FOUND", status_code=404)


class ForbiddenError(MediaLakeError):
    """Access denied (403)."""

    def __init__(self, message: str = "Access denied") -> None:
        super().__init__(message, error_code="FORBIDDEN", status_code=403)


class TenantMismatchError(MediaLakeError):
    """Cross-tenant access attempted (403)."""

    def __init__(self, message: str = "Cross-tenant access denied") -> None:
        super().__init__(message, error_code="TENANT_MISMATCH", status_code=403)


class ConflictError(MediaLakeError):
    """Resource already exists or version conflict (409)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="CONFLICT", status_code=409)


class RateLimitedError(MediaLakeError):
    """Rate limit exceeded (429).

    Attributes:
        retry_after: Seconds until the client can retry.
        limit: The rate limit that was exceeded.
        remaining: Remaining requests (always 0 when raised).
        reset_time: Unix timestamp when the limit resets.
    """

    def __init__(
        self,
        message: str = "Rate limit exceeded",
        retry_after: int = 60,
        limit: int = 100,
        reset_time: int = 0,
    ) -> None:
        super().__init__(message, error_code="RATE_LIMITED", status_code=429)
        self.retry_after = retry_after
        self.limit = limit
        self.remaining = 0
        self.reset_time = reset_time


class SystemResourceError(MediaLakeError):
    """Cannot modify a system resource (403)."""

    def __init__(self, message: str = "Cannot modify system resource") -> None:
        super().__init__(message, error_code="SYSTEM_RESOURCE", status_code=403)


class RollbackFailedError(MediaLakeError):
    """Raised when a rollback operation fails (500).

    This is a critical error indicating that a compensating transaction
    failed, potentially leaving the system in an inconsistent state.
    """

    def __init__(self, message: str, original_error: str | None = None) -> None:
        full_message = message
        if original_error:
            full_message = f"{message}. Original error: {original_error}"
        super().__init__(full_message, error_code="ROLLBACK_FAILED", status_code=500)
        self.original_error = original_error


class UnauthorizedError(MediaLakeError):
    """Missing or expired authentication token (401)."""

    def __init__(self, message: str = "Authentication required") -> None:
        super().__init__(message, error_code="UNAUTHORIZED", status_code=401)


class MethodNotAllowedError(MediaLakeError):
    """HTTP method not allowed on this resource (405)."""

    def __init__(self, message: str = "Method not allowed") -> None:
        super().__init__(message, error_code="METHOD_NOT_ALLOWED", status_code=405)


class PayloadTooLargeError(MediaLakeError):
    """Request body exceeds size limit (413)."""

    def __init__(self, message: str = "Payload too large") -> None:
        super().__init__(message, error_code="PAYLOAD_TOO_LARGE", status_code=413)


class UnprocessableEntityError(MediaLakeError):
    """Semantically invalid request (422)."""

    def __init__(self, message: str = "Unprocessable entity") -> None:
        super().__init__(message, error_code="UNPROCESSABLE_ENTITY", status_code=422)


class CircuitBreakerOpenError(MediaLakeError):
    """Circuit breaker is open for a downstream service (503)."""

    def __init__(self, service_name: str) -> None:
        super().__init__(
            f"Service temporarily unavailable: {service_name}",
            error_code="SERVICE_UNAVAILABLE",
            status_code=503,
        )
        self.service_name = service_name


class DependencyUnavailableError(MediaLakeError):
    """A downstream dependency failed in a way that says nothing about the data (503).

    Raised when a read that would normally answer "exists / does not exist" fails
    for another reason (throttling, access denied, an internal error). Callers
    must not treat it as "not found": deciding that something is absent from a
    failed read is how a transient fault turns into a destructive branch.
    """

    def __init__(self, service_name: str, message: str | None = None) -> None:
        super().__init__(
            message or f"Dependency temporarily unavailable: {service_name}",
            error_code="SERVICE_UNAVAILABLE",
            status_code=503,
        )
        self.service_name = service_name


class ErrorCodes:
    """Machine-readable error codes for API responses.

    Provides string constants matching HTTP error semantics,
    co-located with exception classes for discoverability.
    """

    # Client errors (4xx)
    VALIDATION_ERROR: str = "VALIDATION_ERROR"
    INVALID_PAGINATION_TOKEN: str = "INVALID_PAGINATION_TOKEN"
    INVALID_TOKEN: str = "INVALID_TOKEN"
    INVALID_API_KEY: str = "INVALID_API_KEY"
    FORBIDDEN: str = "FORBIDDEN"
    TENANT_MISMATCH: str = "TENANT_MISMATCH"
    SYSTEM_RESOURCE: str = "SYSTEM_RESOURCE"
    NOT_FOUND: str = "NOT_FOUND"
    CONFLICT: str = "CONFLICT"
    RATE_LIMITED: str = "RATE_LIMITED"
    # Review Service catalog (closed set). Co-located here so
    # every domain reads its machine-readable codes from one place.
    REVIEW_NOT_FOUND: str = "REVIEW_NOT_FOUND"
    ASSET_NOT_FOUND: str = "ASSET_NOT_FOUND"
    REVIEW_TYPE_NOT_FOUND: str = "REVIEW_TYPE_NOT_FOUND"
    QUEUE_NOT_FOUND: str = "QUEUE_NOT_FOUND"
    SELF_REVIEW_FORBIDDEN: str = "SELF_REVIEW_FORBIDDEN"
    NO_VALID_REVIEWERS: str = "NO_VALID_REVIEWERS"
    INVALID_DECISION: str = "INVALID_DECISION"
    CHECKLIST_INCOMPLETE: str = "CHECKLIST_INCOMPLETE"
    INVALID_TRANSITION: str = "INVALID_TRANSITION"
    LIMIT_EXCEEDED: str = "LIMIT_EXCEEDED"
    DUPLICATE_REVIEW: str = "DUPLICATE_REVIEW"
    REVIEW_ALREADY_DECIDED: str = "REVIEW_ALREADY_DECIDED"
    REVIEW_CLOSED: str = "REVIEW_CLOSED"
    IDEMPOTENCY_CONFLICT: str = "IDEMPOTENCY_CONFLICT"
    NOT_ASSIGNED: str = "NOT_ASSIGNED"
    TIMEOUT_EXPIRED: str = "TIMEOUT_EXPIRED"
    ASSET_DELETED: str = "ASSET_DELETED"
    SEARCH_UNAVAILABLE: str = "SEARCH_UNAVAILABLE"
    # Segment-plane errors. These codes are emitted by the Assets API's typed
    # request, validation, and optimistic-concurrency responses.
    SEGMENT_VALIDATION_FAILED: str = "SEGMENT_VALIDATION_FAILED"
    SEGMENT_VERSION_CONFLICT: str = "SEGMENT_VERSION_CONFLICT"
    # Chunk-keyed lane (live-source-read-efficiency): a range is required on a
    # range-only lane; a chunk's rows changed under a write; a chunk would pass its
    # size limit; a promote/reject named a version that is not pending; an assembly's
    # staged rows expired before its commit.
    RANGE_REQUIRED: str = "RANGE_REQUIRED"
    REPLACE_RANGE_REQUIRED: str = "REPLACE_RANGE_REQUIRED"
    SEGMENT_CHUNK_CONFLICT: str = "SEGMENT_CHUNK_CONFLICT"
    SEGMENT_CHUNK_TOO_LARGE: str = "SEGMENT_CHUNK_TOO_LARGE"
    SEGMENT_VERSION_NOT_PENDING: str = "SEGMENT_VERSION_NOT_PENDING"
    ASSEMBLY_EXPIRED: str = "ASSEMBLY_EXPIRED"
    SEGMENT_FIELD_NOT_EDITABLE: str = "SEGMENT_FIELD_NOT_EDITABLE"
    SEGMENT_SCHEMA_UNAVAILABLE: str = "SEGMENT_SCHEMA_UNAVAILABLE"
    SEGMENT_ID_CONFLICT: str = "SEGMENT_ID_CONFLICT"
    SEGMENT_GRAIN_MISMATCH: str = "SEGMENT_GRAIN_MISMATCH"
    # Server errors (5xx)
    INTERNAL_ERROR: str = "INTERNAL_ERROR"
    CIRCUIT_BREAKER_OPEN: str = "CIRCUIT_BREAKER_OPEN"
    ROLLBACK_FAILED: str = "ROLLBACK_FAILED"
    SERVICE_UNAVAILABLE: str = "SERVICE_UNAVAILABLE"
    # Dashboard-specific errors
    INVALID_LAYOUT: str = "INVALID_LAYOUT"
    MAX_WIDGETS_EXCEEDED: str = "MAX_WIDGETS_EXCEEDED"
    MAX_DASHBOARDS_EXCEEDED: str = "MAX_DASHBOARDS_EXCEEDED"
    VERSION_CONFLICT: str = "VERSION_CONFLICT"
