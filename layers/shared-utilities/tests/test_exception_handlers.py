"""Tests for shared_utilities.exception_handlers — P2 API/Response module.

Covers: each exception type to HTTP status mapping, Pydantic ValidationError,
boto3 ClientError mapping, JSON decode errors, ValueError handling.
"""

import json
from unittest.mock import MagicMock, patch

from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from botocore.exceptions import ClientError
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from shared_utilities.exception_handlers import register_exception_handlers
from shared_utilities.exceptions import (
    CircuitBreakerOpenError,
    ConflictError,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    RateLimitedError,
    TenantMismatchError,
    UnauthorizedError,
    ValidationError,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_app_with_handlers():
    """Create a real resolver and register exception handlers."""
    app = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(app)
    return app


def _resolve_exception(app, exception):
    """Register a route that raises the given exception, then resolve it."""
    route_path = f"/test-{id(exception)}"

    @app.get(route_path)
    def _raise():
        raise exception

    event = {
        "httpMethod": "GET",
        "path": route_path,
        "resource": route_path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "requestId": "test-req-id",
            "stage": "test",
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": None,
        "isBase64Encoded": False,
    }
    context = MagicMock()
    return app.resolve(event, context)


# ---------------------------------------------------------------------------
# MediaLakeError subclass mapping
# ---------------------------------------------------------------------------


class TestMediaLakeErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_validation_error_400(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "VALIDATION_ERROR"}})
        resp = _resolve_exception(self.app, ValidationError("Bad input", field="name"))
        assert resp["statusCode"] == 400

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_not_found_error_404(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "NOT_FOUND"}})
        resp = _resolve_exception(self.app, NotFoundError("Item not found"))
        assert resp["statusCode"] == 404

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_forbidden_error_403(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "FORBIDDEN"}})
        resp = _resolve_exception(self.app, ForbiddenError("Access denied"))
        assert resp["statusCode"] == 403

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_tenant_mismatch_error_403(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "TENANT_MISMATCH"}})
        resp = _resolve_exception(self.app, TenantMismatchError())
        assert resp["statusCode"] == 403

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_conflict_error_409(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "CONFLICT"}})
        resp = _resolve_exception(self.app, ConflictError("Already exists"))
        assert resp["statusCode"] == 409

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_unauthorized_error_401(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "UNAUTHORIZED"}})
        resp = _resolve_exception(self.app, UnauthorizedError())
        assert resp["statusCode"] == 401

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_generic_media_lake_error_500(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "INTERNAL_ERROR"}})
        resp = _resolve_exception(self.app, MediaLakeError("Server error"))
        assert resp["statusCode"] == 500


# ---------------------------------------------------------------------------
# Rate limited with headers
# ---------------------------------------------------------------------------


class TestRateLimitedErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_rate_limited_429(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "RATE_LIMITED"}})
        exc = RateLimitedError(retry_after=30, limit=100, reset_time=1700000000)
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 429

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_rate_limited_headers(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "RATE_LIMITED"}})
        exc = RateLimitedError(retry_after=60, limit=50, reset_time=1700000000)
        resp = _resolve_exception(self.app, exc)
        headers = resp.get("multiValueHeaders", resp.get("headers", {}))

        # Powertools may use multiValueHeaders; flatten for checking
        def _get(name):
            val = headers.get(name)
            if isinstance(val, list):
                return val[0]
            return val

        assert _get("Retry-After") == "60"
        assert _get("X-RateLimit-Limit") == "50"


# ---------------------------------------------------------------------------
# Circuit breaker with Retry-After header
# ---------------------------------------------------------------------------


class TestCircuitBreakerErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_circuit_breaker_503(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "SERVICE_UNAVAILABLE"}})
        resp = _resolve_exception(self.app, CircuitBreakerOpenError("cognito"))
        assert resp["statusCode"] == 503

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_circuit_breaker_retry_after(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "SERVICE_UNAVAILABLE"}})
        resp = _resolve_exception(self.app, CircuitBreakerOpenError("cognito"))
        headers = resp.get("multiValueHeaders", resp.get("headers", {}))

        def _get(name):
            val = headers.get(name)
            if isinstance(val, list):
                return val[0]
            return val

        assert _get("Retry-After") == "30"


# ---------------------------------------------------------------------------
# Pydantic ValidationError
# ---------------------------------------------------------------------------


class TestPydanticValidationError:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_pydantic_error_returns_400(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "VALIDATION_ERROR"}})

        class StrictModel(BaseModel):
            name: str = Field(..., min_length=1)

        try:
            StrictModel.model_validate({})
        except PydanticValidationError as e:
            resp = _resolve_exception(self.app, e)
            assert resp["statusCode"] == 400


# ---------------------------------------------------------------------------
# boto3 ClientError mapping
# ---------------------------------------------------------------------------


class TestBoto3ClientErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    def _make_client_error(self, code, message="error"):
        return ClientError(
            {"Error": {"Code": code, "Message": message}},
            "TestOperation",
        )

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_resource_not_found_maps_to_404(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "NOT_FOUND"}})
        exc = self._make_client_error("ResourceNotFoundException")
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 404

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_conditional_check_maps_to_409(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "CONFLICT"}})
        exc = self._make_client_error("ConditionalCheckFailedException")
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 409

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_throttling_maps_to_429(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "RATE_LIMITED"}})
        exc = self._make_client_error("ThrottlingException")
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 429

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_unknown_aws_error_maps_to_500(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "INTERNAL_ERROR"}})
        exc = self._make_client_error("SomeUnknownException")
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 500


# ---------------------------------------------------------------------------
# JSON decode error
# ---------------------------------------------------------------------------


class TestJsonDecodeErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_json_error_returns_400(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "INVALID_JSON"}})
        exc = json.JSONDecodeError("Expecting value", "", 0)
        resp = _resolve_exception(self.app, exc)
        assert resp["statusCode"] == 400


# ---------------------------------------------------------------------------
# ValueError handling
# ---------------------------------------------------------------------------


class TestValueErrorHandling:
    def setup_method(self):
        self.app = _make_app_with_handlers()

    @patch("shared_utilities.exception_handlers._build_error_body")
    def test_value_error_returns_400(self, mock_build):
        mock_build.return_value = json.dumps({"error": {"code": "BAD_REQUEST"}})
        resp = _resolve_exception(self.app, ValueError("Invalid cursor"))
        assert resp["statusCode"] == 400


# ---------------------------------------------------------------------------
# Powertools ServiceError (BadRequestError, NotFoundError, ...)
# ---------------------------------------------------------------------------


class TestPowertoolsServiceErrors:
    """Routes that raise Powertools errors get the same envelope as typed errors.

    Without a handler the resolver answered with ``{"statusCode", "message"}``,
    which the frontend's error parser does not read.
    """

    def setup_method(self):
        self.app = _make_app_with_handlers()

    def test_bad_request_uses_the_standard_envelope(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        resp = _resolve_exception(self.app, BadRequestError("At least one field must be provided"))
        body = json.loads(resp["body"])
        assert resp["statusCode"] == 400
        assert body["error"]["code"] == "BAD_REQUEST"
        assert body["error"]["message"] == "At least one field must be provided"
        assert "meta" in body

    def test_not_found_keeps_its_status(self):
        from aws_lambda_powertools.event_handler.exceptions import NotFoundError as PtNotFound

        resp = _resolve_exception(self.app, PtNotFound("no such thing"))
        assert resp["statusCode"] == 404
        assert json.loads(resp["body"])["error"]["code"] == "NOT_FOUND"

    def test_dict_message_becomes_details(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        resp = _resolve_exception(
            self.app, BadRequestError({"message": "bad field", "field": "name"})
        )
        error = json.loads(resp["body"])["error"]
        assert error["message"] == "bad field"
        assert error["details"] == {"message": "bad field", "field": "name"}

    def test_unmatched_route_still_returns_404(self):
        """The resolver's own not-found path is not a raised ServiceError."""
        event = {
            "httpMethod": "GET",
            "path": "/nowhere",
            "resource": "/nowhere",
            "headers": {},
            "requestContext": {"requestId": "r"},
            "body": None,
            "isBase64Encoded": False,
        }
        assert self.app.resolve(event, MagicMock())["statusCode"] == 404


class TestExceptionObserver:
    """``on_media_lake_error`` sees every MediaLakeError and never changes the answer."""

    def _app(self, observer):
        app = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(app, on_media_lake_error=observer)
        return app

    def test_the_observer_is_called_with_the_error_and_the_response_is_unchanged(self):
        seen: list[MediaLakeError] = []
        error = ConflictError("conflict")
        resp = _resolve_exception(self._app(seen.append), error)
        assert seen == [error]
        assert resp["statusCode"] == 409

    def test_an_observer_that_raises_does_not_change_the_response(self):
        def boom(_ex):
            raise RuntimeError("telemetry down")

        resp = _resolve_exception(self._app(boom), ConflictError("conflict"))
        assert resp["statusCode"] == 409

    def test_no_observer_is_the_default(self):
        resp = _resolve_exception(_make_app_with_handlers(), NotFoundError("gone"))
        assert resp["statusCode"] == 404
