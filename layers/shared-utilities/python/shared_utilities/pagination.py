"""Pagination utilities for Media Lake Lambda functions.

Provides opaque cursor encoding/decoding for DynamoDB pagination and
standardized paginated response envelopes.

Usage:
    from shared_utilities.pagination import encode_cursor, decode_cursor, paginated_response

    # In repository
    cursor = encode_cursor(response.get("LastEvaluatedKey"))

    # In handler
    last_key = decode_cursor(request_cursor) if request_cursor else None
    return paginated_response(items, next_cursor=cursor, total=count)
"""

import base64
import hashlib
import hmac
import json
import os
from typing import Any

from shared_utilities.exceptions import ValidationError


def _resolve_cursor_secret(secret: str | None) -> str:
    """Resolve the HMAC secret for signed cursors, failing closed.

    Uses the explicit ``secret`` argument, else the ``CURSOR_SECRET`` env var.
    Raises if neither is configured — we must NOT fall back to a hardcoded/known
    default, which would let an attacker forge signed cursors and page into other
    tenants' data.
    """
    resolved = secret or os.environ.get("CURSOR_SECRET")
    if not resolved:
        raise RuntimeError(
            "CURSOR_SECRET is not configured; refusing to sign/verify pagination "
            "cursors with a default secret."
        )
    return resolved


def encode_cursor(last_evaluated_key: dict[str, Any] | None) -> str | None:
    """Encode a DynamoDB LastEvaluatedKey as an opaque cursor token.

    Uses URL-safe base64 encoding. For multi-tenant security, use
    encode_signed_cursor() instead.

    Args:
        last_evaluated_key: DynamoDB LastEvaluatedKey dict, or None.

    Returns:
        Base64-encoded cursor string, or None if input is None.
    """
    if last_evaluated_key is None:
        return None
    payload = json.dumps(last_evaluated_key, sort_keys=True, default=str)
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_cursor(token: str) -> dict[str, Any]:
    """Decode an opaque cursor token back to a DynamoDB ExclusiveStartKey.

    Args:
        token: Base64-encoded cursor string.

    Returns:
        DynamoDB key dict for ExclusiveStartKey.

    Raises:
        ValueError: If the token is invalid or corrupted.
    """
    try:
        payload = base64.urlsafe_b64decode(token.encode()).decode()
        return json.loads(payload)
    except (ValueError, json.JSONDecodeError) as e:
        raise ValueError(f"Invalid pagination cursor: {e}") from e


def encode_signed_cursor(
    last_evaluated_key: dict[str, Any] | None,
    secret: str | None = None,
) -> str | None:
    """Encode a cursor with HMAC signature for multi-tenant security.

    Prevents cursor tampering to access other tenants' data.

    Args:
        last_evaluated_key: DynamoDB LastEvaluatedKey dict, or None.
        secret: HMAC secret. Falls back to CURSOR_SECRET env var.

    Returns:
        Signed cursor string, or None if input is None.
    """
    if last_evaluated_key is None:
        return None

    secret = _resolve_cursor_secret(secret)
    payload = json.dumps(last_evaluated_key, sort_keys=True, default=str)
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()[:16]
    combined = json.dumps({"p": payload, "s": signature})
    return base64.urlsafe_b64encode(combined.encode()).decode()


def decode_signed_cursor(
    token: str,
    secret: str | None = None,
) -> dict[str, Any]:
    """Decode and verify a signed cursor token.

    Args:
        token: Signed cursor string.
        secret: HMAC secret. Falls back to CURSOR_SECRET env var.

    Returns:
        DynamoDB key dict for ExclusiveStartKey.

    Raises:
        ValueError: If the token is invalid or signature doesn't match.
    """
    secret = _resolve_cursor_secret(secret)

    try:
        combined = json.loads(base64.urlsafe_b64decode(token.encode()).decode())
        payload = combined["p"]
        expected_sig = combined["s"]
    except (ValueError, json.JSONDecodeError, KeyError) as e:
        raise ValueError(f"Invalid signed cursor: {e}") from e

    actual_sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise ValueError("Cursor signature verification failed")

    return json.loads(payload)


def paginated_response_dict(
    items: list[Any],
    next_cursor: str | None = None,
    total: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Build a plain dict with pagination metadata (for internal use).

    For API responses, use :func:`shared_utilities.api_helpers.paginated_response`
    which returns a Powertools ``Response`` with the standard frontend envelope.

    Args:
        items: List of items for this page.
        next_cursor: Opaque cursor for the next page, or None.
        total: Total count of items (if available/cheap to compute).
        limit: Page size that was requested.

    Returns:
        Dict with items, next_cursor, has_more, and optional total/limit.
    """
    response: dict[str, Any] = {
        "items": items,
        "next_cursor": next_cursor,
        "has_more": next_cursor is not None,
    }
    if total is not None:
        response["total"] = total
    if limit is not None:
        response["limit"] = limit
    return response


def paginated_response(
    items: list[Any],
    *,
    next_cursor: str | None = None,
    has_more: bool | None = None,
    page_size: int | None = None,
    app: Any = None,
) -> Any:
    """Re-export of :func:`shared_utilities.api_helpers.paginated_response`.

    Uses a lazy import to avoid circular dependency.
    """
    from shared_utilities.api_helpers import paginated_response as _impl

    return _impl(items, next_cursor=next_cursor, has_more=has_more, page_size=page_size, app=app)


def validate_pagination_params(
    limit: int | None = None,
    cursor: str | None = None,
    max_limit: int = 100,
    default_limit: int = 20,
) -> tuple[int, str | None]:
    """Validate and normalize pagination parameters.

    Args:
        limit: Requested page size (clamped to max_limit).
        cursor: Pagination cursor (validated for format).
        max_limit: Maximum allowed page size.
        default_limit: Default page size if not specified.

    Returns:
        Tuple of (validated_limit, validated_cursor).
    """
    validated_limit = min(max(limit or default_limit, 1), max_limit)

    validated_cursor = None
    if cursor:
        cursor = cursor.strip()
        if cursor:
            validated_cursor = cursor

    return validated_limit, validated_cursor


def parse_page_size(
    params: dict[str, Any] | None,
    *names: str,
    default: int,
    maximum: int,
) -> int:
    """Parse a page-size query parameter, rejecting junk with a typed 400.

    ``names`` are tried in order (``"pageSize", "page_size", "limit"`` …); the
    first present, non-empty value wins. An absent value returns *default*. A
    non-integer or a value below 1 raises ``ValidationError`` (→ 400
    ``VALIDATION_ERROR`` through the shared exception handlers) instead of
    flowing downstream, where ``0``/``-1`` became a DynamoDB ``Limit`` SDK
    failure, an OpenSearch ``size=-5``, or an unpaginated fallback scan.
    Values above *maximum* are clamped, matching the pre-existing ``min(...)``
    behaviour of the routes that already bounded their upper end.
    """
    raw: Any = None
    field = names[0] if names else "pageSize"
    for name in names:
        value = (params or {}).get(name)
        if value is not None and value != "":
            raw, field = value, name
            break
    if raw is None:
        return default
    try:
        page_size = int(raw)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be an integer", field=field) from None
    if page_size < 1:
        raise ValidationError(f"{field} must be at least 1, got {page_size}", field=field)
    return min(page_size, maximum)


def calculate_offset(page: int, page_size: int) -> int:
    """Calculate offset for offset-based pagination (e.g., OpenSearch).

    Args:
        page: Page number (1-indexed).
        page_size: Items per page.

    Returns:
        Zero-based offset.
    """
    return max(0, (page - 1)) * page_size
