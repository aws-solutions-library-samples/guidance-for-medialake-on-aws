"""Property-based tests for error response schema.

**Error Response Schema**

For any error response, the response body SHALL contain status, error.code,
error.message, error.correlationId, and error.timestamp, and the X-Correlation-Id
header SHALL match the request correlation ID.
"""

import json
import re

from hypothesis import given, settings
from hypothesis import strategies as st
from shared.correlation import CorrelationMiddleware
from shared.errors import (
    ERROR_STATUS_CODES,
    ErrorCodes,
    ErrorResponse,
    RateLimitInfo,
    create_error_response,
    format_api_gateway_error,
    get_rate_limit_headers,
    handle_exception,
)
from shared.exceptions import (
    CircuitBreakerOpenError,
    NotFoundError,
    RateLimitedError,
    TenantMismatchError,
    ValidationError,
)

# ISO 8601 timestamp pattern
ISO_TIMESTAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def is_valid_iso_timestamp(value: str) -> bool:
    """Check if a string is a valid ISO 8601 timestamp."""
    return bool(ISO_TIMESTAMP_PATTERN.match(value))


# Strategies for generating test data
error_code_strategy = st.sampled_from(list(ERROR_STATUS_CODES.keys()))
message_strategy = st.text(min_size=1, max_size=200)
field_strategy = st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz_")
uuid_strategy = st.uuids().map(str)


class TestErrorResponseSchema:
    """Property tests for error response schema compliance."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(
        code=error_code_strategy,
        message=message_strategy,
        correlation_id=uuid_strategy,
    )
    def test_error_response_contains_required_fields(
        self, code: str, message: str, correlation_id: str
    ) -> None:
        """Property: Error response contains status, code, message, correlationId, timestamp.

        **Error Response Schema**
        """
        # Set up correlation context
        CorrelationMiddleware.set_correlation_id(correlation_id)

        error = create_error_response(code, message)
        response_dict = error.to_dict()

        # Verify required fields
        assert "status" in response_dict
        assert "error" in response_dict
        assert "code" in response_dict["error"]
        assert "message" in response_dict["error"]
        assert "correlationId" in response_dict["error"]
        assert "timestamp" in response_dict["error"]

        # Verify values
        assert response_dict["error"]["code"] == code
        assert response_dict["error"]["message"] == message
        assert response_dict["error"]["correlationId"] == correlation_id
        assert is_valid_iso_timestamp(response_dict["error"]["timestamp"])

    @settings(max_examples=100)
    @given(
        code=error_code_strategy,
        message=message_strategy,
        field=field_strategy,
    )
    def test_validation_error_includes_field(self, code: str, message: str, field: str) -> None:
        """Property: Validation errors include the field property.

        **Error Response Schema**
        """
        error = ErrorResponse(
            status=400,
            code=code,
            message=message,
            field=field,
        )
        response_dict = error.to_dict()

        assert "field" in response_dict["error"]
        assert response_dict["error"]["field"] == field

    @settings(max_examples=100)
    @given(
        code=error_code_strategy,
        message=message_strategy,
        correlation_id=uuid_strategy,
    )
    def test_api_gateway_response_includes_correlation_header(
        self, code: str, message: str, correlation_id: str
    ) -> None:
        """Property: API Gateway response includes X-Correlation-Id header.

        **Error Response Schema**
        """
        CorrelationMiddleware.set_correlation_id(correlation_id)

        error = create_error_response(code, message)
        response = format_api_gateway_error(error)

        assert "headers" in response
        assert "X-Correlation-Id" in response["headers"]
        assert response["headers"]["X-Correlation-Id"] == correlation_id

    @settings(max_examples=100)
    @given(code=error_code_strategy)
    def test_status_code_matches_error_code(self, code: str) -> None:
        """Property: HTTP status code matches the error code mapping."""
        error = create_error_response(code, "Test message")

        expected_status = ERROR_STATUS_CODES[code]
        assert error.status == expected_status


class TestRateLimitHeaders:
    """Property tests for rate limit response headers."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(
        limit=st.integers(min_value=1, max_value=10000),
        remaining=st.integers(min_value=0, max_value=10000),
        reset_time=st.integers(min_value=1000000000, max_value=2000000000),
        retry_after=st.integers(min_value=1, max_value=3600),
    )
    def test_rate_limit_headers_contain_required_fields(
        self, limit: int, remaining: int, reset_time: int, retry_after: int
    ) -> None:
        """Property: Rate limit headers contain all required fields.

        **Rate Limit Response Headers**
        """
        rate_limit_info = RateLimitInfo(
            limit=limit,
            remaining=remaining,
            reset_time=reset_time,
            retry_after=retry_after,
        )

        headers = get_rate_limit_headers(rate_limit_info)

        assert "Retry-After" in headers
        assert "X-RateLimit-Limit" in headers
        assert "X-RateLimit-Remaining" in headers
        assert "X-RateLimit-Reset" in headers

        assert headers["Retry-After"] == str(retry_after)
        assert headers["X-RateLimit-Limit"] == str(limit)
        assert headers["X-RateLimit-Remaining"] == str(remaining)
        assert headers["X-RateLimit-Reset"] == str(reset_time)

    @settings(max_examples=100)
    @given(
        limit=st.integers(min_value=1, max_value=10000),
        remaining=st.integers(min_value=0, max_value=10000),
        reset_time=st.integers(min_value=1000000000, max_value=2000000000),
        retry_after=st.integers(min_value=1, max_value=3600),
    )
    def test_rate_limit_error_includes_headers(
        self, limit: int, remaining: int, reset_time: int, retry_after: int
    ) -> None:
        """Property: Rate limit error response includes rate limit headers."""
        rate_limit_info = RateLimitInfo(
            limit=limit,
            remaining=remaining,
            reset_time=reset_time,
            retry_after=retry_after,
        )

        error = create_error_response(ErrorCodes.RATE_LIMITED, "Rate limit exceeded")
        response = format_api_gateway_error(error, rate_limit_info)

        assert response["statusCode"] == 429
        assert "Retry-After" in response["headers"]
        assert "X-RateLimit-Limit" in response["headers"]
        assert "X-RateLimit-Remaining" in response["headers"]
        assert "X-RateLimit-Reset" in response["headers"]


class TestExceptionHandling:
    """Property tests for exception to error response mapping."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(message=message_strategy, field=field_strategy)
    def test_validation_error_maps_correctly(self, message: str, field: str) -> None:
        """Property: ValidationError maps to VALIDATION_ERROR with field."""
        exception = ValidationError(message, field=field)
        response = handle_exception(exception)

        body = json.loads(response["body"])

        assert response["statusCode"] == 400
        assert body["error"]["code"] == ErrorCodes.VALIDATION_ERROR
        assert body["error"]["field"] == field

    @settings(max_examples=100)
    @given(message=message_strategy)
    def test_tenant_mismatch_error_maps_correctly(self, message: str) -> None:
        """Property: TenantMismatchError maps to TENANT_MISMATCH."""
        exception = TenantMismatchError(message)
        response = handle_exception(exception)

        body = json.loads(response["body"])

        assert response["statusCode"] == 403
        assert body["error"]["code"] == ErrorCodes.TENANT_MISMATCH

    @settings(max_examples=100)
    @given(message=message_strategy)
    def test_not_found_error_maps_correctly(self, message: str) -> None:
        """Property: NotFoundError maps to NOT_FOUND."""
        exception = NotFoundError(message)
        response = handle_exception(exception)

        body = json.loads(response["body"])

        assert response["statusCode"] == 404
        assert body["error"]["code"] == ErrorCodes.NOT_FOUND

    @settings(max_examples=100)
    @given(service_name=st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz"))
    def test_circuit_breaker_error_maps_correctly(self, service_name: str) -> None:
        """Property: CircuitBreakerOpenError maps to CIRCUIT_BREAKER_OPEN."""
        exception = CircuitBreakerOpenError(service_name)
        response = handle_exception(exception)

        body = json.loads(response["body"])

        assert response["statusCode"] == 503
        assert body["error"]["code"] == ErrorCodes.CIRCUIT_BREAKER_OPEN

    @settings(max_examples=100)
    @given(
        retry_after=st.integers(min_value=1, max_value=3600),
        limit=st.integers(min_value=1, max_value=10000),
        reset_time=st.integers(min_value=1000000000, max_value=2000000000),
    )
    def test_rate_limited_error_includes_headers(
        self, retry_after: int, limit: int, reset_time: int
    ) -> None:
        """Property: RateLimitedError response includes rate limit headers."""
        exception = RateLimitedError(
            retry_after=retry_after,
            limit=limit,
            reset_time=reset_time,
        )
        response = handle_exception(exception)

        assert response["statusCode"] == 429
        assert response["headers"]["Retry-After"] == str(retry_after)
        assert response["headers"]["X-RateLimit-Limit"] == str(limit)

    @settings(max_examples=50)
    @given(message=message_strategy)
    def test_unknown_exception_maps_to_internal_error(self, message: str) -> None:
        """Property: Unknown exceptions map to INTERNAL_ERROR."""
        exception = RuntimeError(message)
        response = handle_exception(exception)

        body = json.loads(response["body"])

        assert response["statusCode"] == 500
        assert body["error"]["code"] == ErrorCodes.INTERNAL_ERROR


class TestResponseBodyParsing:
    """Property tests for response body JSON parsing."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(
        code=error_code_strategy,
        message=message_strategy,
    )
    def test_response_body_is_valid_json(self, code: str, message: str) -> None:
        """Property: Response body is valid JSON."""
        error = create_error_response(code, message)
        response = format_api_gateway_error(error)

        # Should not raise
        body = json.loads(response["body"])

        assert isinstance(body, dict)
        assert "status" in body
        assert "error" in body
