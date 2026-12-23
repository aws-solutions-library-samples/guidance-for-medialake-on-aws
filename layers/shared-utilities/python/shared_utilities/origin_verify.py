"""X-Origin-Verify header validation for CloudFront integration.

This module provides validation of the X-Origin-Verify header to ensure
requests originated from CloudFront and not directly to API Gateway.

The X-Origin-Verify header is injected by CloudFront with a secret value
that only CloudFront and the Lambda functions know. This prevents direct
access to API Gateway, ensuring all requests go through CloudFront.

Usage:
    from shared_utilities.origin_verify import require_origin_verify

    @require_origin_verify
    def handler(event, context):
        # Request is verified to come from CloudFront
        ...

    # Or validate manually:
    from shared_utilities.origin_verify import validate_origin_verify

    if not validate_origin_verify(event):
        return {"statusCode": 403, ...}
"""

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache, wraps
from typing import Any


@lru_cache(maxsize=1)
def _get_origin_verify_secret() -> str:
    """Retrieve and cache the X-Origin-Verify secret from Secrets Manager.

    The secret ARN is provided via X_ORIGIN_VERIFY_SECRET_ARN environment variable.
    The value is cached for the lifetime of the Lambda execution context using
    LRU cache, which means the secret is only fetched once per cold start.

    Returns:
        The secret value string

    Raises:
        ValueError: If the environment variable is not set
        ClientError: If the secret cannot be retrieved from Secrets Manager
    """
    secret_arn = os.environ.get("X_ORIGIN_VERIFY_SECRET_ARN")
    if not secret_arn:
        raise ValueError("X_ORIGIN_VERIFY_SECRET_ARN environment variable not set")

    # Import boto3 here to avoid import overhead when not needed
    import boto3

    client = boto3.client("secretsmanager")
    response = client.get_secret_value(SecretId=secret_arn)

    # The secret is stored as JSON with "headerValue" key
    # This matches the format created by SecretStringGenerator in CDK
    secret_data = json.loads(response["SecretString"])
    return secret_data["headerValue"]


def validate_origin_verify(event: dict[str, Any]) -> bool:
    """Validate the X-Origin-Verify header in the request.

    This function checks if the X-Origin-Verify header is present and
    matches the expected secret value. The header name comparison is
    case-insensitive as per HTTP standards.

    Args:
        event: API Gateway event dictionary

    Returns:
        True if the header is valid, False otherwise
    """
    # network.private_deployment: there is no CloudFront to add the header. The front door is
    # the execute-api VPC endpoint (the API's resource policy refuses any other), and
    # API Gateway records which endpoint a request came through. A request through that
    # endpoint passes; with the variable unset (public mode) this path never opens.
    front_door_vpce = os.environ.get("ORIGIN_VPC_ENDPOINT_ID", "").strip()
    if front_door_vpce:
        identity = (event.get("requestContext") or {}).get("identity") or {}
        if identity.get("vpceId") == front_door_vpce:
            return True

    # Extract headers (case-insensitive)
    headers = event.get("headers") or {}

    # Headers can be lowercase or mixed case depending on API Gateway config
    header_value = None
    for key, value in headers.items():
        if key.lower() == "x-origin-verify":
            header_value = value
            break

    if not header_value:
        return False

    try:
        expected_value = _get_origin_verify_secret()
        return header_value == expected_value
    except Exception:
        # Fail closed — don't expose details
        return False


def require_origin_verify(func: Callable) -> Callable:
    """Decorator to enforce X-Origin-Verify header validation.

    Ensures requests include a valid X-Origin-Verify header, indicating
    they came through CloudFront. Requests without a valid header receive
    a 403 Forbidden response.

    Args:
        func: The Lambda handler function to wrap

    Returns:
        Wrapped function that validates X-Origin-Verify before execution
    """

    @wraps(func)
    def wrapper(event: dict[str, Any], context: Any) -> dict[str, Any]:
        if not validate_origin_verify(event):
            return {
                "statusCode": 403,
                "headers": {
                    "Content-Type": "application/json",
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "Content-Type,Authorization,X-Correlation-Id",
                    "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
                },
                "body": json.dumps(
                    {
                        "error": {
                            "code": "FORBIDDEN",
                            "message": "Access denied",
                        },
                        "meta": {
                            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        },
                    }
                ),
            }
        return func(event, context)

    return wrapper
