"""Tests for shared_utilities.exception_handlers module.

Covers register_exception_handlers and the mapping of each exception type
to the correct HTTP status code and standard error envelope.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from shared_utilities.exception_handlers import (
    _BOTO3_ERROR_MAP,
    _build_error_body,
    register_exception_handlers,
)
from shared_utilities.exceptions import (
    CircuitBreakerOpenError,
    ConflictError,
    ForbiddenError,
    MediaLakeError,
    MethodNotAllowedError,
    NotFoundError,
    PayloadTooLargeError,
    RateLimitedError,
    UnauthorizedError,
    UnprocessableEntityError,
    ValidationError,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _register_and_get_handlers(app: MagicMock) -> dict:
    """Register exception handlers on a mock app and return the handler map.

    Returns a dict mapping exception type to the handler function.
    """
    handlers = {}

    def capture_handler(exc_type):
        def decorator(func):
            handlers[exc_type] = func
            return func

        return decorator

    app.exception_handler = capture_handler
    register_exception_handlers(app)
    return handlers


# ---------------------------------------------------------------------------
# Tests: _build_error_body
# ---------------------------------------------------------------------------


class TestBuildErrorBody:
    """Test the internal _build_error_body helper."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_basic_error_body(self) -> None:
        """Error body has error and meta."""
        body = json.loads(_build_error_body(400, "BAD_REQUEST", "Bad input"))
        assert body["error"]["code"] == "BAD_REQUEST"
        assert body["error"]["message"] == "Bad input"
        assert "timestamp" in body["meta"]

    def test_error_body_with_details(self) -> None:
        """Error body includes details when provided."""
        details = {"errors": [{"field": "name", "message": "Required"}]}
        body = json.loads(
            _build_error_body(400, "VALIDATION_ERROR", "Validation failed", details=details)
        )
        assert body["error"]["details"] == details

    def test_error_body_without_details(self) -> None:
        """Error body omits details key when not provided."""
        body = json.loads(_build_error_body(500, "INTERNAL_ERROR", "Error"))
        assert "details" not in body["error"]

    def test_error_body_includes_context_ids(self) -> None:
        """Error body meta includes requestId and correlationId from context."""
        set_request_context(RequestContext(request_id="req-x", correlation_id="corr-y"))
        body = json.loads(_build_error_body(400, "ERR", "msg"))
        assert body["meta"]["requestId"] == "req-x"
        assert body["meta"]["correlationId"] == "corr-y"


# ---------------------------------------------------------------------------
# Tests: register_exception_handlers
# ---------------------------------------------------------------------------


class TestRegisterExceptionHandlers:
    """Test that register_exception_handlers registers all expected types."""

    def test_registers_all_handler_types(self) -> None:
        """All expected exception types are registered."""
        app = MagicMock()
        handlers = _register_and_get_handlers(app)

        # At minimum, MediaLakeError should be registered
        assert MediaLakeError in handlers

    def test_registers_pydantic_validation_error(self) -> None:
        """Pydantic ValidationError is registered."""
        from pydantic import ValidationError as PydanticValidationError

        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        assert PydanticValidationError in handlers

    def test_registers_client_error(self) -> None:
        """boto3 ClientError is registered."""
        from botocore.exceptions import ClientError

        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        assert ClientError in handlers

    def test_registers_json_decode_error(self) -> None:
        """json.JSONDecodeError is registered."""
        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        assert json.JSONDecodeError in handlers

    def test_registers_value_error(self) -> None:
        """ValueError is registered."""
        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        assert ValueError in handlers


# ---------------------------------------------------------------------------
# Tests: MediaLakeError handler
# ---------------------------------------------------------------------------


@patch("shared_utilities.exception_handlers.logger")
class TestMediaLakeErrorHandler:
    """Test handling of MediaLakeError and its subclasses."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def _get_handler(self) -> callable:
        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        return handlers[MediaLakeError]

    def test_validation_error_returns_400(self, mock_logger: MagicMock) -> None:
        """ValidationError maps to 400."""
        handler = self._get_handler()
        resp = handler(ValidationError("Name is required", field="name"))
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body["error"]["code"] == "VALIDATION_ERROR"

    def test_not_found_error_returns_404(self, mock_logger: MagicMock) -> None:
        """NotFoundError maps to 404."""
        handler = self._get_handler()
        resp = handler(NotFoundError("Asset not found"))
        assert resp.status_code == 404
        body = json.loads(resp.body)
        assert body["error"]["code"] == "NOT_FOUND"

    def test_forbidden_error_returns_403(self, mock_logger: MagicMock) -> None:
        """ForbiddenError maps to 403."""
        handler = self._get_handler()
        resp = handler(ForbiddenError("Access denied"))
        assert resp.status_code == 403
        body = json.loads(resp.body)
        assert body["error"]["code"] == "FORBIDDEN"

    def test_conflict_error_returns_409(self, mock_logger: MagicMock) -> None:
        """ConflictError maps to 409."""
        handler = self._get_handler()
        resp = handler(ConflictError("Already exists"))
        assert resp.status_code == 409
        body = json.loads(resp.body)
        assert body["error"]["code"] == "CONFLICT"

    def test_rate_limited_error_returns_429_with_headers(self, mock_logger: MagicMock) -> None:
        """RateLimitedError maps to 429 with rate limit headers."""
        handler = self._get_handler()
        ex = RateLimitedError(retry_after=30, limit=100, reset_time=1234567890)
        resp = handler(ex)
        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "30"
        assert resp.headers["X-RateLimit-Limit"] == "100"
        assert resp.headers["X-RateLimit-Remaining"] == "0"
        assert resp.headers["X-RateLimit-Reset"] == "1234567890"

    def test_circuit_breaker_error_returns_503_with_retry(self, mock_logger: MagicMock) -> None:
        """CircuitBreakerOpenError maps to 503 with Retry-After header."""
        handler = self._get_handler()
        resp = handler(CircuitBreakerOpenError("downstream-service"))
        assert resp.status_code == 503
        assert resp.headers["Retry-After"] == "30"

    def test_field_generates_details(self, mock_logger: MagicMock) -> None:
        """MediaLakeError with a field surfaces that field in the error body."""
        handler = self._get_handler()
        resp = handler(ValidationError("Too short", field="name"))
        body = json.loads(resp.body)
        assert body["error"]["field"] == "name"
        assert body["error"]["message"] == "Too short"

    def test_error_envelope_format(self, mock_logger: MagicMock) -> None:
        """Error response follows the standard envelope format."""
        handler = self._get_handler()
        resp = handler(NotFoundError("Not here"))
        body = json.loads(resp.body)
        assert "error" in body
        assert "meta" in body

    def test_unauthorized_error_returns_401(self, mock_logger: MagicMock) -> None:
        """UnauthorizedError maps to 401."""
        handler = self._get_handler()
        resp = handler(UnauthorizedError("Token expired"))
        assert resp.status_code == 401
        body = json.loads(resp.body)
        assert body["error"]["code"] == "UNAUTHORIZED"
        assert body["error"]["message"] == "Token expired"

    def test_unauthorized_error_default_message(self, mock_logger: MagicMock) -> None:
        """UnauthorizedError uses default message when none provided."""
        handler = self._get_handler()
        resp = handler(UnauthorizedError())
        assert resp.status_code == 401
        body = json.loads(resp.body)
        assert body["error"]["message"] == "Authentication required"

    def test_method_not_allowed_error_returns_405(self, mock_logger: MagicMock) -> None:
        """MethodNotAllowedError maps to 405."""
        handler = self._get_handler()
        resp = handler(MethodNotAllowedError("POST not allowed"))
        assert resp.status_code == 405
        body = json.loads(resp.body)
        assert body["error"]["code"] == "METHOD_NOT_ALLOWED"

    def test_payload_too_large_error_returns_413(self, mock_logger: MagicMock) -> None:
        """PayloadTooLargeError maps to 413."""
        handler = self._get_handler()
        resp = handler(PayloadTooLargeError("Body exceeds 10MB limit"))
        assert resp.status_code == 413
        body = json.loads(resp.body)
        assert body["error"]["code"] == "PAYLOAD_TOO_LARGE"

    def test_unprocessable_entity_error_returns_422(self, mock_logger: MagicMock) -> None:
        """UnprocessableEntityError maps to 422."""
        handler = self._get_handler()
        resp = handler(UnprocessableEntityError("Cannot archive a draft asset"))
        assert resp.status_code == 422
        body = json.loads(resp.body)
        assert body["error"]["code"] == "UNPROCESSABLE_ENTITY"


# ---------------------------------------------------------------------------
# Tests: Pydantic ValidationError handler
# ---------------------------------------------------------------------------


@patch("shared_utilities.exception_handlers.logger")
class TestPydanticValidationHandler:
    """Test handling of Pydantic ValidationError."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def _get_handler(self) -> callable:
        from pydantic import ValidationError as PydanticValidationError

        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        return handlers[PydanticValidationError]

    def test_pydantic_error_returns_400(self, mock_logger: MagicMock) -> None:
        """Pydantic validation errors map to 400."""
        from pydantic import BaseModel, Field

        class TestModel(BaseModel):
            name: str = Field(..., min_length=1)

        handler = self._get_handler()
        try:
            TestModel.model_validate({"name": ""})
        except Exception as e:
            resp = handler(e)
            assert resp.status_code == 400
            body = json.loads(resp.body)
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["field"] == "name"

    def test_pydantic_error_details_have_field_and_message(self, mock_logger: MagicMock) -> None:
        """Each detail entry has field and message keys."""
        from pydantic import BaseModel

        class TestModel(BaseModel):
            age: int

        handler = self._get_handler()
        try:
            TestModel.model_validate({"age": "not_a_number"})
        except Exception as e:
            resp = handler(e)
            body = json.loads(resp.body)
            # A single validation error surfaces field + message directly.
            assert body["error"]["field"] == "age"
            assert body["error"]["message"]


# ---------------------------------------------------------------------------
# Tests: ClientError handler
# ---------------------------------------------------------------------------


@patch("shared_utilities.exception_handlers.logger")
class TestClientErrorHandler:
    """Test handling of boto3 ClientError."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def _get_handler(self) -> callable:
        from botocore.exceptions import ClientError

        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        return handlers[ClientError]

    def _make_client_error(self, code: str, message: str = "Error") -> Exception:
        from botocore.exceptions import ClientError

        return ClientError(
            {"Error": {"Code": code, "Message": message}},
            "TestOperation",
        )

    def test_resource_not_found_maps_to_404(self, mock_logger: MagicMock) -> None:
        """ResourceNotFoundException maps to 404."""
        handler = self._get_handler()
        resp = handler(self._make_client_error("ResourceNotFoundException"))
        assert resp.status_code == 404
        body = json.loads(resp.body)
        assert body["error"]["code"] == "NOT_FOUND"

    def test_conditional_check_maps_to_409(self, mock_logger: MagicMock) -> None:
        """ConditionalCheckFailedException maps to 409."""
        handler = self._get_handler()
        resp = handler(self._make_client_error("ConditionalCheckFailedException"))
        assert resp.status_code == 409
        body = json.loads(resp.body)
        assert body["error"]["code"] == "CONFLICT"

    def test_access_denied_maps_to_403(self, mock_logger: MagicMock) -> None:
        """AccessDeniedException maps to 403."""
        handler = self._get_handler()
        resp = handler(self._make_client_error("AccessDeniedException"))
        assert resp.status_code == 403

    def test_throttling_maps_to_429(self, mock_logger: MagicMock) -> None:
        """ThrottlingException maps to 429."""
        handler = self._get_handler()
        resp = handler(self._make_client_error("ThrottlingException"))
        assert resp.status_code == 429

    def test_unknown_error_maps_to_500(self, mock_logger: MagicMock) -> None:
        """Unknown AWS errors map to 500."""
        handler = self._get_handler()
        resp = handler(self._make_client_error("SomeUnknownException"))
        assert resp.status_code == 500
        body = json.loads(resp.body)
        assert body["error"]["code"] == "INTERNAL_ERROR"
        # Should not leak the original AWS message
        assert body["error"]["message"] == "An internal error occurred"

    def test_all_mapped_codes_have_status(self, mock_logger: MagicMock) -> None:
        """All codes in _BOTO3_ERROR_MAP produce correct HTTP status codes."""
        handler = self._get_handler()
        for aws_code, (expected_status, expected_api_code) in _BOTO3_ERROR_MAP.items():
            resp = handler(self._make_client_error(aws_code))
            assert resp.status_code == expected_status, (
                f"{aws_code} should map to {expected_status}"
            )


# ---------------------------------------------------------------------------
# Tests: JSONDecodeError handler
# ---------------------------------------------------------------------------


@patch("shared_utilities.exception_handlers.logger")
class TestJsonDecodeErrorHandler:
    """Test handling of json.JSONDecodeError."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_json_error_returns_400(self, mock_logger: MagicMock) -> None:
        """JSONDecodeError maps to 400 with INVALID_JSON code."""
        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        handler = handlers[json.JSONDecodeError]

        ex = json.JSONDecodeError("Expecting value", "{invalid", 0)
        resp = handler(ex)
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body["error"]["code"] == "INVALID_JSON"


# ---------------------------------------------------------------------------
# Tests: ValueError handler
# ---------------------------------------------------------------------------


@patch("shared_utilities.exception_handlers.logger")
class TestValueErrorHandler:
    """Test handling of ValueError."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_value_error_returns_400(self, mock_logger: MagicMock) -> None:
        """ValueError maps to 400 with BAD_REQUEST code."""
        app = MagicMock()
        handlers = _register_and_get_handlers(app)
        handler = handlers[ValueError]

        resp = handler(ValueError("Invalid cursor"))
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body["error"]["code"] == "BAD_REQUEST"
        assert body["error"]["message"] == "Invalid cursor"
