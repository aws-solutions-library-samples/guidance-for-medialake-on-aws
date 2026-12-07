"""Property-based tests for correlation ID propagation.

**Correlation ID Propagation**

For any request, the response SHALL include X-Correlation-Id header that either
matches the request header or is a newly generated UUID, and all logs for that
request SHALL include the same correlation ID.
"""

import re

from hypothesis import given, settings
from hypothesis import strategies as st
from shared.correlation import (
    CorrelationMiddleware,
    correlation_id,
    get_correlation_context,
    request_id,
    with_correlation,
)

# UUID regex pattern
UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def is_valid_uuid(value: str) -> bool:
    """Check if a string is a valid UUID format."""
    return bool(UUID_PATTERN.match(value))


# Strategies for generating test data
uuid_strategy = st.uuids().map(str)
header_case_strategy = st.sampled_from(["X-Correlation-Id", "x-correlation-id"])


class TestCorrelationIdExtraction:
    """Property tests for correlation ID extraction from headers."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_uses_provided_correlation_id(self, provided_id: str) -> None:
        """Property: When X-Correlation-Id header is provided, use that value.

        **Correlation ID Propagation**
        """
        headers = {"X-Correlation-Id": provided_id}

        corr_id, req_id = CorrelationMiddleware.extract_or_generate(headers)

        assert corr_id == provided_id
        assert is_valid_uuid(req_id)

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy, header_name=header_case_strategy)
    def test_case_insensitive_header_lookup(self, provided_id: str, header_name: str) -> None:
        """Property: Header lookup is case-insensitive.

        **Correlation ID Propagation**
        """
        headers = {header_name: provided_id}

        corr_id, _ = CorrelationMiddleware.extract_or_generate(headers)

        assert corr_id == provided_id

    @settings(max_examples=100)
    @given(st.none() | st.fixed_dictionaries({}))
    def test_generates_uuid_when_no_header(self, headers) -> None:
        """Property: When no correlation header, generate a valid UUID.

        **Correlation ID Propagation**
        """
        corr_id, req_id = CorrelationMiddleware.extract_or_generate(headers)

        assert is_valid_uuid(corr_id)
        assert is_valid_uuid(req_id)

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_always_generates_new_request_id(self, provided_id: str) -> None:
        """Property: Request ID is always newly generated, never from headers.

        **Correlation ID Propagation**
        """
        headers = {
            "X-Correlation-Id": provided_id,
            "X-Request-Id": "should-be-ignored",
        }

        _, req_id = CorrelationMiddleware.extract_or_generate(headers)

        assert req_id != "should-be-ignored"
        assert is_valid_uuid(req_id)


class TestCorrelationContextStorage:
    """Property tests for correlation context storage."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_stores_correlation_id_in_context(self, provided_id: str) -> None:
        """Property: Correlation ID is stored in context variable.

        **Correlation ID Propagation**
        """
        headers = {"X-Correlation-Id": provided_id}

        CorrelationMiddleware.extract_or_generate(headers)

        assert CorrelationMiddleware.get_correlation_id() == provided_id
        assert correlation_id.get() == provided_id

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_stores_request_id_in_context(self, provided_id: str) -> None:
        """Property: Request ID is stored in context variable."""
        headers = {"X-Correlation-Id": provided_id}

        _, req_id = CorrelationMiddleware.extract_or_generate(headers)

        assert CorrelationMiddleware.get_request_id() == req_id
        assert request_id.get() == req_id


class TestResponseHeaders:
    """Property tests for response header generation."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_response_headers_include_correlation_id(self, provided_id: str) -> None:
        """Property: Response headers include X-Correlation-Id matching context.

        **Correlation ID Propagation**
        """
        headers = {"X-Correlation-Id": provided_id}

        CorrelationMiddleware.extract_or_generate(headers)
        response_headers = CorrelationMiddleware.get_response_headers()

        assert response_headers["X-Correlation-Id"] == provided_id

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_response_headers_include_request_id(self, provided_id: str) -> None:
        """Property: Response headers include X-Request-Id matching context.

        **Correlation ID Propagation**
        """
        headers = {"X-Correlation-Id": provided_id}

        _, req_id = CorrelationMiddleware.extract_or_generate(headers)
        response_headers = CorrelationMiddleware.get_response_headers()

        assert response_headers["X-Request-Id"] == req_id


class TestCorrelationContext:
    """Property tests for correlation context helper."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_get_correlation_context_returns_both_ids(self, provided_id: str) -> None:
        """Property: get_correlation_context returns both IDs for logging.

        **Correlation ID Propagation**
        """
        headers = {"X-Correlation-Id": provided_id}

        _, req_id = CorrelationMiddleware.extract_or_generate(headers)
        context = get_correlation_context()

        assert context["correlationId"] == provided_id
        assert context["requestId"] == req_id


class TestCorrelationDecorator:
    """Property tests for the with_correlation decorator."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=100)
    @given(provided_id=uuid_strategy)
    def test_decorator_extracts_correlation_from_event(self, provided_id: str) -> None:
        """Property: Decorator extracts correlation ID from Lambda event headers."""
        captured_corr_id = None

        @with_correlation
        def handler(event, context):
            nonlocal captured_corr_id
            captured_corr_id = CorrelationMiddleware.get_correlation_id()
            return {"statusCode": 200}

        event = {"headers": {"X-Correlation-Id": provided_id}}
        handler(event, None)

        assert captured_corr_id == provided_id

    @settings(max_examples=100)
    @given(st.fixed_dictionaries({}))
    def test_decorator_generates_correlation_when_missing(self, event) -> None:
        """Property: Decorator generates correlation ID when not in headers."""
        captured_corr_id = None

        @with_correlation
        def handler(event, context):
            nonlocal captured_corr_id
            captured_corr_id = CorrelationMiddleware.get_correlation_id()
            return {"statusCode": 200}

        handler(event, None)

        assert is_valid_uuid(captured_corr_id)


class TestCorrelationIdUniqueness:
    """Property tests for correlation ID uniqueness."""

    def setup_method(self) -> None:
        """Clear correlation context before each test."""
        CorrelationMiddleware.clear()

    @settings(max_examples=50)
    @given(st.integers(min_value=2, max_value=10))
    def test_generated_request_ids_are_unique(self, num_requests: int) -> None:
        """Property: Each call generates a unique request ID."""
        request_ids = set()

        for _ in range(num_requests):
            CorrelationMiddleware.clear()
            _, req_id = CorrelationMiddleware.extract_or_generate({})
            request_ids.add(req_id)

        assert len(request_ids) == num_requests

    @settings(max_examples=50)
    @given(st.integers(min_value=2, max_value=10))
    def test_generated_correlation_ids_are_unique(self, num_requests: int) -> None:
        """Property: Each call without header generates a unique correlation ID."""
        correlation_ids = set()

        for _ in range(num_requests):
            CorrelationMiddleware.clear()
            corr_id, _ = CorrelationMiddleware.extract_or_generate({})
            correlation_ids.add(corr_id)

        assert len(correlation_ids) == num_requests
