"""Tests for shared_utilities.http_exceptions module.

Covers the exception hierarchy, default status codes, __str__ representation,
classify_status_code() helper, and property-based randomised classification.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from shared_utilities.exceptions import MediaLakeError
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpClientError,
    HttpConflictError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpTooManyRequestsError,
    HttpUnauthorizedError,
    HttpUnexpectedError,
    classify_status_code,
)

# ---------------------------------------------------------------------------
# Exception creation
# ---------------------------------------------------------------------------


class TestExceptionCreation:
    """Each exception type creates correctly with all kwargs."""

    def test_http_client_error_all_kwargs(self) -> None:
        """HttpClientError accepts all keyword arguments."""
        exc = HttpClientError(
            "upstream failed",
            error_code="CUSTOM",
            status_code=503,
            upstream_status_code=500,
            response_body='{"err": true}',
            response_headers={"Content-Type": "application/json"},
            endpoint="https://api.example.com/items",
            service_name="item-service",
        )
        assert exc.message == "upstream failed"
        assert exc.error_code == "CUSTOM"
        assert exc.status_code == 503
        assert exc.upstream_status_code == 500
        assert exc.response_body == '{"err": true}'
        assert exc.response_headers == {"Content-Type": "application/json"}
        assert exc.endpoint == "https://api.example.com/items"
        assert exc.service_name == "item-service"

    def test_http_client_error_defaults(self) -> None:
        """HttpClientError has sensible defaults for optional fields."""
        exc = HttpClientError("fail")
        assert exc.error_code == "UPSTREAM_ERROR"
        assert exc.status_code == 502
        assert exc.upstream_status_code is None
        assert exc.response_body is None
        assert exc.response_headers is None
        assert exc.endpoint == ""
        assert exc.service_name == ""

    def test_http_network_error_creation(self) -> None:
        """HttpNetworkError accepts upstream context kwargs."""
        exc = HttpNetworkError(
            "DNS resolution failed",
            endpoint="https://api.example.com",
            service_name="api",
        )
        assert exc.message == "DNS resolution failed"
        assert exc.endpoint == "https://api.example.com"
        assert exc.service_name == "api"

    def test_http_bad_request_error_creation(self) -> None:
        """HttpBadRequestError accepts upstream context kwargs."""
        exc = HttpBadRequestError(
            "invalid payload",
            upstream_status_code=400,
            response_body="bad request",
        )
        assert exc.upstream_status_code == 400
        assert exc.response_body == "bad request"

    def test_http_too_many_requests_error_retry_after(self) -> None:
        """HttpTooManyRequestsError stores retry_after."""
        exc = HttpTooManyRequestsError("rate limited", retry_after=30.0)
        assert exc.retry_after == 30.0

    def test_http_too_many_requests_error_retry_after_none(self) -> None:
        """HttpTooManyRequestsError defaults retry_after to None."""
        exc = HttpTooManyRequestsError("rate limited")
        assert exc.retry_after is None


# ---------------------------------------------------------------------------
# Exception inheritance
# ---------------------------------------------------------------------------


class TestExceptionInheritance:
    """All subclasses inherit from HttpClientError which inherits from MediaLakeError."""

    @pytest.mark.parametrize(
        "exc_class",
        [
            HttpNetworkError,
            HttpBadRequestError,
            HttpUnauthorizedError,
            HttpNotFoundError,
            HttpConflictError,
            HttpTooManyRequestsError,
            HttpServerError,
            HttpTimeoutError,
            HttpUnexpectedError,
        ],
    )
    def test_inherits_http_client_error(self, exc_class: type) -> None:
        """Each subclass is an instance of HttpClientError."""
        exc = exc_class("test")
        assert isinstance(exc, HttpClientError)

    @pytest.mark.parametrize(
        "exc_class",
        [
            HttpClientError,
            HttpNetworkError,
            HttpBadRequestError,
            HttpUnauthorizedError,
            HttpNotFoundError,
            HttpConflictError,
            HttpTooManyRequestsError,
            HttpServerError,
            HttpTimeoutError,
            HttpUnexpectedError,
        ],
    )
    def test_inherits_media_lake_error(self, exc_class: type) -> None:
        """Every exception is an instance of MediaLakeError."""
        exc = exc_class("test")
        assert isinstance(exc, MediaLakeError)

    def test_all_are_exceptions(self) -> None:
        """HttpClientError is a standard Python Exception."""
        assert issubclass(HttpClientError, Exception)


# ---------------------------------------------------------------------------
# Default status codes
# ---------------------------------------------------------------------------


class TestDefaultStatusCodes:
    """Verify each exception type's default status_code and error_code."""

    def test_http_client_error_defaults(self) -> None:
        exc = HttpClientError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_ERROR"

    def test_http_network_error_defaults(self) -> None:
        exc = HttpNetworkError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_NETWORK_ERROR"
        assert exc.upstream_status_code is None

    def test_http_bad_request_error_defaults(self) -> None:
        exc = HttpBadRequestError("x")
        assert exc.status_code == 500
        assert exc.error_code == "UPSTREAM_BAD_REQUEST"

    def test_http_unauthorized_error_defaults(self) -> None:
        exc = HttpUnauthorizedError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_UNAUTHORIZED"

    def test_http_not_found_error_defaults(self) -> None:
        exc = HttpNotFoundError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_NOT_FOUND"

    def test_http_conflict_error_defaults(self) -> None:
        exc = HttpConflictError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_CONFLICT"

    def test_http_too_many_requests_error_defaults(self) -> None:
        exc = HttpTooManyRequestsError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_RATE_LIMITED"

    def test_http_server_error_defaults(self) -> None:
        exc = HttpServerError("x")
        assert exc.status_code == 502
        assert exc.error_code == "UPSTREAM_SERVER_ERROR"

    def test_http_timeout_error_defaults(self) -> None:
        exc = HttpTimeoutError("x")
        assert exc.status_code == 504
        assert exc.error_code == "UPSTREAM_TIMEOUT"

    def test_http_unexpected_error_defaults(self) -> None:
        exc = HttpUnexpectedError("x")
        assert exc.status_code == 500
        assert exc.error_code == "UPSTREAM_UNEXPECTED_ERROR"


# ---------------------------------------------------------------------------
# __str__ representation
# ---------------------------------------------------------------------------


class TestStrRepresentation:
    """__str__ includes service_name, endpoint, upstream_status_code."""

    def test_full_context(self) -> None:
        exc = HttpClientError(
            "Something broke",
            service_name="my-svc",
            endpoint="https://api.example.com/items",
            upstream_status_code=503,
        )
        s = str(exc)
        assert "[my-svc]" in s
        assert "https://api.example.com/items" in s
        assert "(HTTP 503)" in s
        assert "Something broke" in s

    def test_no_context(self) -> None:
        exc = HttpClientError("bare error")
        s = str(exc)
        assert "bare error" in s
        # No brackets or HTTP prefix when fields are empty/None
        assert "[" not in s
        assert "HTTP" not in s

    def test_service_name_only(self) -> None:
        exc = HttpClientError("err", service_name="svc")
        s = str(exc)
        assert "[svc]" in s
        assert "err" in s

    def test_endpoint_only(self) -> None:
        exc = HttpClientError("err", endpoint="/foo")
        s = str(exc)
        assert "/foo" in s


# ---------------------------------------------------------------------------
# classify_status_code
# ---------------------------------------------------------------------------


class TestClassifyStatusCode:
    """Maps status codes correctly to exception subclasses."""

    def test_400_returns_bad_request(self) -> None:
        exc = classify_status_code(400, message="bad")
        assert isinstance(exc, HttpBadRequestError)
        assert exc.upstream_status_code == 400

    def test_401_returns_unauthorized(self) -> None:
        exc = classify_status_code(401, message="unauth")
        assert isinstance(exc, HttpUnauthorizedError)

    def test_403_returns_unauthorized(self) -> None:
        exc = classify_status_code(403, message="forbidden")
        assert isinstance(exc, HttpUnauthorizedError)

    def test_404_returns_not_found(self) -> None:
        exc = classify_status_code(404, message="missing")
        assert isinstance(exc, HttpNotFoundError)

    def test_409_returns_conflict(self) -> None:
        exc = classify_status_code(409, message="conflict")
        assert isinstance(exc, HttpConflictError)

    def test_429_returns_too_many_requests(self) -> None:
        exc = classify_status_code(429, message="throttled")
        assert isinstance(exc, HttpTooManyRequestsError)

    def test_500_returns_server_error(self) -> None:
        exc = classify_status_code(500, message="server")
        assert isinstance(exc, HttpServerError)

    def test_502_returns_server_error(self) -> None:
        exc = classify_status_code(502, message="bad gw")
        assert isinstance(exc, HttpServerError)

    def test_503_returns_server_error(self) -> None:
        exc = classify_status_code(503, message="unavail")
        assert isinstance(exc, HttpServerError)

    def test_504_returns_server_error(self) -> None:
        exc = classify_status_code(504, message="timeout")
        assert isinstance(exc, HttpServerError)

    def test_418_returns_unexpected(self) -> None:
        """Unrecognised status codes map to HttpUnexpectedError."""
        exc = classify_status_code(418, message="teapot")
        assert isinstance(exc, HttpUnexpectedError)

    def test_302_returns_unexpected(self) -> None:
        """Redirect codes map to HttpUnexpectedError."""
        exc = classify_status_code(302, message="redirect")
        assert isinstance(exc, HttpUnexpectedError)

    def test_upstream_status_code_set_by_default(self) -> None:
        """classify_status_code sets upstream_status_code automatically."""
        exc = classify_status_code(404, message="gone")
        assert exc.upstream_status_code == 404

    def test_kwargs_forwarded(self) -> None:
        """Extra kwargs are forwarded to the exception constructor."""
        exc = classify_status_code(
            500,
            message="boom",
            endpoint="/api/things",
            service_name="things-svc",
            response_body='{"error":"internal"}',
        )
        assert exc.endpoint == "/api/things"
        assert exc.service_name == "things-svc"
        assert exc.response_body == '{"error":"internal"}'


# ---------------------------------------------------------------------------
# Property-based: random status codes always classify to valid exception
# ---------------------------------------------------------------------------


class TestPropertyBasedClassification:
    """Hypothesis property-based tests for classify_status_code."""

    @given(st.integers(min_value=100, max_value=599))
    def test_any_http_status_classifies_without_error(self, status_code: int) -> None:
        """Any HTTP status code produces a valid HttpClientError subclass."""
        exc = classify_status_code(status_code, message="test")
        assert isinstance(exc, HttpClientError)
        assert exc.upstream_status_code == status_code

    @given(st.integers(min_value=500, max_value=599))
    def test_5xx_always_server_error(self, status_code: int) -> None:
        """All 5xx codes map to HttpServerError."""
        exc = classify_status_code(status_code, message="test")
        assert isinstance(exc, HttpServerError)

    @given(
        st.integers(min_value=100, max_value=599).filter(
            lambda x: x not in {400, 401, 403, 404, 409, 429} and not (500 <= x < 600)
        )
    )
    def test_unmapped_codes_return_unexpected(self, status_code: int) -> None:
        """Codes without explicit mapping return HttpUnexpectedError."""
        exc = classify_status_code(status_code, message="test")
        assert isinstance(exc, HttpUnexpectedError)


# ---------------------------------------------------------------------------
# Exception handler registration
# ---------------------------------------------------------------------------


class TestExceptionHandlerRegistration:
    """Verify HttpClientError is handled by register_exception_handlers."""

    def test_http_client_error_handler_registered(self) -> None:
        """HttpClientError subclasses MediaLakeError, so the registered
        MediaLakeError handler covers it (no separate registration)."""
        from unittest.mock import MagicMock

        from shared_utilities.exception_handlers import register_exception_handlers

        app = MagicMock()
        register_exception_handlers(app)

        # Collect all exception types that had handlers registered
        registered_types = []
        for call in app.exception_handler.call_args_list:
            registered_types.append(call[0][0])

        assert issubclass(HttpClientError, MediaLakeError)
        assert MediaLakeError in registered_types

    def test_http_client_error_is_media_lake_error(self) -> None:
        """HttpClientError is a MediaLakeError subclass, so the single
        MediaLakeError handler catches it without a dedicated handler."""
        assert issubclass(HttpClientError, MediaLakeError)
