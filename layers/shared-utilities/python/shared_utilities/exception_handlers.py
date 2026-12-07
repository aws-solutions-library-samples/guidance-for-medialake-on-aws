"""Centralized exception handlers for API Gateway resolvers.

Register once on the APIGatewayRestResolver and every route gets
consistent error mapping without writing @app.exception_handler
in each handler file.

Usage:
    from shared_utilities.exception_handlers import register_exception_handlers

    app = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(app)
"""

import json
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import (
    APIGatewayRestResolver,
    Response,
    content_types,
)
from aws_lambda_powertools.event_handler.exceptions import ServiceError
from botocore.exceptions import ClientError
from pydantic import ValidationError as PydanticValidationError

from shared_utilities.exceptions import (
    CircuitBreakerOpenError,
    MediaLakeError,
    RateLimitedError,
)

logger = Logger(child=True)

#: Error codes for Powertools ``ServiceError`` statuses, matching the codes the
#: typed MediaLakeError subclasses already use for the same status.
_SERVICE_ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    408: "REQUEST_TIMEOUT",
    413: "PAYLOAD_TOO_LARGE",
    500: "INTERNAL_ERROR",
    503: "SERVICE_UNAVAILABLE",
}

# Map boto3 ClientError codes to HTTP status + error codes
_BOTO3_ERROR_MAP: dict[str, tuple[int, str]] = {
    "ResourceNotFoundException": (404, "NOT_FOUND"),
    "ConditionalCheckFailedException": (409, "CONFLICT"),
    "TransactionCanceledException": (409, "CONFLICT"),
    "AccessDeniedException": (403, "FORBIDDEN"),
    "ProvisionedThroughputExceededException": (429, "RATE_LIMITED"),
    "ThrottlingException": (429, "RATE_LIMITED"),
    "RequestLimitExceeded": (429, "RATE_LIMITED"),
    "ValidationException": (400, "VALIDATION_ERROR"),
    "ItemCollectionSizeLimitExceededException": (400, "LIMIT_EXCEEDED"),
}


def _build_error_body(
    status_code: int,
    code: str,
    message: str,
    field: str | None = None,
    details: dict[str, Any] | list | None = None,
) -> str:
    """Build a standardized error response body."""
    from shared_utilities.api_helpers import _build_meta

    error: dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if field:
        error["field"] = field
    if details:
        error["details"] = details

    return json.dumps({"error": error, "meta": _build_meta()}, default=str)


def register_exception_handlers(
    app: APIGatewayRestResolver,
    on_media_lake_error: Callable[[MediaLakeError], None] | None = None,
) -> None:
    """Register all exception handlers on the resolver.

    This should be called once during handler module initialization,
    right after creating the APIGatewayRestResolver.

    Args:
        app: The APIGatewayRestResolver instance.
        on_media_lake_error: Optional observer called with every ``MediaLakeError`` before
            it is rendered (a service counts specific codes with it). It never changes the
            response: an exception it raises is logged and dropped.
    """

    @app.exception_handler(MediaLakeError)
    def handle_media_lake_error(ex: MediaLakeError) -> Response:
        """Handle all MediaLakeError subclasses."""
        if on_media_lake_error is not None:
            try:
                on_media_lake_error(ex)
            except Exception:  # an observer must not change the answer
                logger.warning("exception observer failed", exc_info=True)
        logger.warning(
            "Application error",
            extra={
                "error_code": ex.error_code,
                "status_code": ex.status_code,
                "error_message": ex.message,
                "field": ex.field,
            },
        )

        headers = {}

        # Add rate limit headers for 429 responses
        if isinstance(ex, RateLimitedError):
            headers["Retry-After"] = str(ex.retry_after)
            headers["X-RateLimit-Limit"] = str(ex.limit)
            headers["X-RateLimit-Remaining"] = str(ex.remaining)
            if ex.reset_time:
                headers["X-RateLimit-Reset"] = str(ex.reset_time)

        # Add Retry-After for circuit breaker
        if isinstance(ex, CircuitBreakerOpenError):
            headers["Retry-After"] = "30"

        return Response(
            status_code=ex.status_code,
            content_type=content_types.APPLICATION_JSON,
            headers=headers if headers else None,
            body=_build_error_body(
                ex.status_code,
                ex.error_code,
                ex.message,
                field=ex.field,
                # Typed errors carry contract payloads (e.g. DUPLICATE_REVIEW
                # existing-review ids, LIMIT_EXCEEDED limits) — forward them.
                # Raisers own the content: never park secrets in ``details``.
                details=ex.details or None,
            ),
        )

    @app.exception_handler(ServiceError)
    def handle_powertools_service_error(ex: ServiceError) -> Response:
        """Render Powertools HTTP errors (``BadRequestError`` etc.) in the standard envelope.

        Many routes raise ``aws_lambda_powertools`` errors directly. Without this
        handler the resolver answered them with its own
        ``{"statusCode": 400, "message": ...}`` body, which the frontend's error
        parser does not read, so users saw a generic failure instead of the
        reason.
        """
        status = int(ex.status_code)
        message, details = (
            (str(ex.msg.get("message") or HTTPStatus(status).phrase), ex.msg)
            if isinstance(ex.msg, dict)
            else (str(ex.msg), None)
        )
        code = _SERVICE_ERROR_CODES.get(status, HTTPStatus(status).name)
        if status >= 500:
            logger.error("Service error", extra={"status_code": status, "error_message": message})
        else:
            logger.warning(
                "Request rejected", extra={"status_code": status, "error_message": message}
            )
        return Response(
            status_code=status,
            content_type=content_types.APPLICATION_JSON,
            body=_build_error_body(status, code, message, details=details),
        )

    @app.exception_handler(PydanticValidationError)
    def handle_pydantic_error(ex: PydanticValidationError) -> Response:
        """Handle Pydantic validation errors."""
        errors = ex.errors()
        first = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first.get("loc", []))
        message = first.get("msg", "Validation failed")

        logger.warning(
            "Validation error",
            extra={"field": field, "error_message": message, "error_count": len(errors)},
        )

        details = {"errors": errors} if len(errors) > 1 else None

        return Response(
            status_code=400,
            content_type=content_types.APPLICATION_JSON,
            body=_build_error_body(
                400,
                "VALIDATION_ERROR",
                f"{field}: {message}" if field else message,
                field=field or None,
                details=details,
            ),
        )

    @app.exception_handler(ClientError)
    def handle_boto3_error(ex: ClientError) -> Response:
        """Handle boto3 ClientError with smart mapping."""
        error_code = ex.response.get("Error", {}).get("Code", "")
        error_message = ex.response.get("Error", {}).get("Message", str(ex))

        mapped = _BOTO3_ERROR_MAP.get(error_code)
        if mapped:
            status_code, api_code = mapped
            logger.warning(
                "AWS service error (mapped)",
                extra={
                    "aws_error_code": error_code,
                    "status_code": status_code,
                    "error_message": error_message,
                },
            )
        else:
            # Unknown AWS error → 500
            status_code = 500
            api_code = "INTERNAL_ERROR"
            error_message = "An internal error occurred"
            logger.error(
                "AWS service error (unmapped)",
                extra={"aws_error_code": error_code, "original_message": str(ex)},
            )

        return Response(
            status_code=status_code,
            content_type=content_types.APPLICATION_JSON,
            body=_build_error_body(status_code, api_code, error_message),
        )

    @app.exception_handler(json.JSONDecodeError)
    def handle_json_error(ex: json.JSONDecodeError) -> Response:
        """Handle malformed JSON in request body."""
        logger.warning("Invalid JSON in request body", extra={"error": str(ex)})
        return Response(
            status_code=400,
            content_type=content_types.APPLICATION_JSON,
            body=_build_error_body(400, "INVALID_JSON", "Request body is not valid JSON"),
        )

    @app.exception_handler(ValueError)
    def handle_value_error(ex: ValueError) -> Response:
        """Handle ValueError (often from cursor decoding, UUID parsing, etc.)."""
        logger.warning("Value error", extra={"error_message": str(ex)})
        return Response(
            status_code=400,
            content_type=content_types.APPLICATION_JSON,
            body=_build_error_body(400, "BAD_REQUEST", str(ex)),
        )
