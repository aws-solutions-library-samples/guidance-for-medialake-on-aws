"""Response formatting utilities."""

from datetime import UTC, datetime
from typing import Any


def format_error_response(code: str, message: str) -> dict[str, Any]:
    """Format error response for unauthorized access.

    Args:
        code: Error code
        message: Error message

    Returns:
        Error response dict following standard envelope.
    """
    return {
        "statusCode": 401,
        "body": {
            "error": {
                "code": code,
                "message": message,
            },
            "meta": {
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
        },
    }
