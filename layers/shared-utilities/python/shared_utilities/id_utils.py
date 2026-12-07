"""ID generation and validation utilities for Media Lake Lambda functions.

Provides a single source of truth for ID generation, making it easy to
swap UUID4 for ULID or another format later without touching every handler.

Usage:
    from shared_utilities.id_utils import new_id, new_prefixed_id, validate_uuid

    asset_id = new_id()                      # "a1b2c3d4-..."
    prefixed = new_prefixed_id("ast")        # "ast_a1b2c3d4"
    validated = validate_uuid(path_param)    # UUID or raises BadRequestError
"""

import time
import uuid
from uuid import UUID

from aws_lambda_powertools.event_handler.exceptions import BadRequestError


def new_id() -> str:
    """Generate a new unique ID.

    Currently uses UUID4. This is the single swap point to migrate
    to ULID or another format in the future.

    Returns:
        String UUID.
    """
    return str(uuid.uuid4())


def new_short_id(length: int = 8) -> str:
    """Generate a short hex ID for S3 paths, upload slugs, etc.

    Args:
        length: Number of hex characters (default 8).

    Returns:
        Hex string like "a1b2c3d4".
    """
    return uuid.uuid4().hex[:length]


def new_prefixed_id(prefix: str) -> str:
    """Generate a prefixed ID for self-describing identifiers.

    Makes IDs immediately recognizable in logs and DynamoDB:
    "ast_a1b2c3d4", "col_e5f6g7h8", "wfl_i9j0k1l2"

    Args:
        prefix: Short prefix (e.g., "ast", "col", "wfl", "job").

    Returns:
        Prefixed ID like "ast_a1b2c3d4e5f6g7h8".
    """
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def new_sortable_id() -> str:
    """Generate a time-sortable unique ID.

    Combines millisecond timestamp with random suffix for IDs that
    sort chronologically. Useful for processing jobs, audit logs,
    and notifications where time ordering matters.

    Format: {timestamp_hex}_{random_hex} (total ~25 chars)

    Returns:
        Sortable ID like "018d5f3a1b2c_a1b2c3d4e5f6".
    """
    ts_hex = format(int(time.time() * 1000), "012x")
    rand_hex = uuid.uuid4().hex[:12]
    return f"{ts_hex}_{rand_hex}"


def validate_uuid(value: str, field_name: str = "id") -> UUID:
    """Validate and parse a UUID string, raising BadRequestError on failure.

    Args:
        value: String to validate as UUID.
        field_name: Field name for error message.

    Returns:
        Parsed UUID object.

    Raises:
        BadRequestError: If the value is not a valid UUID.
    """
    try:
        return UUID(value)
    except (ValueError, AttributeError) as e:
        raise BadRequestError(f"Invalid {field_name} format. Expected UUID.") from e


def is_valid_uuid(value: str) -> bool:
    """Check if a string is a valid UUID without raising.

    Args:
        value: String to check.

    Returns:
        True if valid UUID, False otherwise.
    """
    try:
        UUID(value)
        return True
    except (ValueError, AttributeError):
        return False
