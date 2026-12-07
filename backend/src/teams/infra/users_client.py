"""Cross-service client for the Users Service — AWS adapter.

Uses SigV4-signed IAM requests to call the Users API via API Gateway.
"""

import json
import os
import urllib.request
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)


#: The users list route reads ``pageSize`` (max 100) and ``cursor``. Sending
#: neither returned only the default first page of 50, so larger tenants had
#: users missing from the team-member picker and member names left blank.
_PAGE_SIZE = 100
_MAX_PAGES = 10


def list_tenant_users(tenant_id: str) -> list[dict[str, Any]]:
    """Fetch users for a tenant from the Users Service, following the cursor.

    Args:
        tenant_id: Tenant ID to filter users by.

    Returns:
        List of user dicts with userId, email, givenName, familyName, sorted
        by display name. Empty when the service is unreachable.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set, returning empty user list")
        return []

    users: list[dict[str, Any]] = []
    cursor: str | None = None
    try:
        for _ in range(_MAX_PAGES):
            url = f"{service_url(ServicePaths.USERS)}?pageSize={_PAGE_SIZE}"
            if cursor:
                url += f"&cursor={quote(cursor, safe='')}"
            body = _signed_get(url, tenant_id)
            if body is None:
                return []
            users.extend(_page_users(body))
            cursor = _next_cursor(body)
            if not cursor:
                break
        else:
            logger.warning("User list truncated at the page bound", extra={"rows": len(users)})
    except Exception as e:
        logger.error("Failed to fetch users from Users Service", extra={"error": str(e)})
        return []

    result = [
        {
            "userId": u.get("userId", ""),
            "email": u.get("email", ""),
            "givenName": u.get("givenName", ""),
            "familyName": u.get("familyName", ""),
        }
        for u in users
        if u.get("userId")
    ]
    # Sort by friendly name (given+family), falling back to email, so the
    # picker is alphabetical and predictable.
    result.sort(
        key=lambda u: f"{u['givenName']} {u['familyName']}".strip().lower() or u["email"].lower()
    )
    return result


def _signed_get(url: str, tenant_id: str) -> dict[str, Any] | None:
    """Signed GET (SigV4 + identity proof); ``None`` when no credentials are available."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        # REQUEST authorizers don't receive the caller's IAM userArn, so the
        # authorizer's IAM strategy resolves the calling service from this
        # trusted header (network access is already gated by execute-api:Invoke).
        # Without it the internal SigV4 call fails closed → 401 → empty list.
        "X-Source-Service": "TeamsService",
    }
    aws_request = AWSRequest(method="GET", url=url, headers=headers)
    raw_credentials = BotocoreSession().get_credentials()
    if raw_credentials is None:
        logger.error("No AWS credentials available for SigV4 signing")
        return None
    sign_platform_request(
        aws_request,
        credentials=raw_credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310  # nosec B310
        return json.loads(resp.read().decode())


def _page_users(body: dict[str, Any]) -> list[dict[str, Any]]:
    # The Users Service paginated list returns items under ``data.items``
    # (not ``data.users``); reading the wrong key silently returned []
    # → empty available-users dropdown AND team members stored with blank
    # email/name (shown as the raw UID). Accept ``items`` first, ``users``
    # as a fallback, and a bare list.
    data = body.get("data", {})
    if isinstance(data, list):
        return data
    return data.get("items") or data.get("users") or []


def _next_cursor(body: dict[str, Any]) -> str | None:
    data = body.get("data")
    pagination = data.get("pagination") if isinstance(data, dict) else None
    if isinstance(pagination, dict) and pagination.get("hasMore", True):
        cursor = pagination.get("nextCursor")
        return str(cursor) if cursor else None
    return None
