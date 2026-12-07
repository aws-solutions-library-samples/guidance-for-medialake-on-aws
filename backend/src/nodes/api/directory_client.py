"""Service-to-service client for the Teams, Users and review Queues APIs (node field
option sources).

Resolves team and user options for node field dropdowns (e.g. the agent-trigger
node's ``allowedTeams`` / ``allowedUsers`` filters) *without* requiring the
pipeline editor to hold teams/users permissions of their own. Each request is
signed with the nodes service's own IAM identity (SigV4) and authenticated by
the shared custom authorizer as a SERVICE principal (``SERVICE#nodes-api``);
the caller's tenant is forwarded via ``X-Tenant-ID`` so results stay
tenant-scoped.

Mirrors ``connectors_client`` — the nodes service calls the teams/users public
APIs rather than reading their data stores directly, keeping domain boundaries
intact. Both functions degrade to ``[]`` on any failure so the node form still
renders (empty dropdown) instead of erroring.
"""

import json
import os
import urllib.error
import urllib.request
from urllib.parse import quote

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

_TIMEOUT_SECONDS = 10
#: The teams and users list routes read ``pageSize`` (max 100) and ``cursor``.
#: This client used to send ``limit=200``, which both ignore, so every dropdown
#: stopped at their default first page of 50.
_PAGE_SIZE = 100
_MAX_PAGES = 10


def _signed_get(url: str, tenant_id: str) -> dict:
    """Perform a SigV4-signed service GET, returning the parsed JSON body or {}."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        # Names this caller to the shared custom authorizer's IAM strategy so it
        # resolves to SERVICE#nodes-api (needs teams:list/read, users:list/read and
        # reviews:read for the queue picker).
        "X-Source-Service": "nodes-api",
    }
    try:
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        session = BotocoreSession()
        raw = session.get_credentials()
        if raw is None:
            logger.error("No AWS credentials available for SigV4 signing")
            return {}
        sign_platform_request(
            aws_request,
            credentials=raw.get_frozen_credentials(),
            region=os.environ.get("AWS_REGION", "us-east-1"),
        )
        req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:  # noqa: S310  # nosec B310
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        logger.error("Service GET failed", extra={"url": url, "error": str(e)})
        return {}


def _all_items(service_path: str, tenant_id: str) -> list:
    """Every row of a paginated list, up to ``_MAX_PAGES`` pages."""
    rows: list = []
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        url = f"{service_url(service_path)}?pageSize={_PAGE_SIZE}"
        if cursor:
            url += f"&cursor={quote(cursor, safe='')}"
        body = _signed_get(url, tenant_id)
        rows.extend(_items(body))
        cursor = _next_cursor(body)
        if not cursor:
            return rows
    logger.warning(
        "Directory list truncated at the page bound",
        extra={"path": service_path, "rows": len(rows)},
    )
    return rows


def _next_cursor(body: dict) -> str | None:
    data = body.get("data") if isinstance(body, dict) else None
    pagination = data.get("pagination") if isinstance(data, dict) else None
    if isinstance(pagination, dict) and pagination.get("hasMore", True):
        cursor = pagination.get("nextCursor")
        return str(cursor) if cursor else None
    return None


def _items(body: dict) -> list:
    data = body.get("data", body)
    if isinstance(data, dict):
        return data.get("items", []) if isinstance(data.get("items"), list) else []
    return data if isinstance(data, list) else []


def list_team_options(tenant_id: str) -> list[dict[str, str]]:
    """Return team options as ``[{"id", "name"}]`` for a tenant (empty on failure)."""
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning empty team options")
        return []
    options: list[dict[str, str]] = []
    for item in _all_items(ServicePaths.TEAMS, tenant_id):
        if not isinstance(item, dict):
            continue
        team_id = item.get("teamId") or item.get("id") or item.get("team_id")
        name = item.get("name") or item.get("title") or team_id
        if team_id:
            options.append({"id": str(team_id), "name": str(name)})
    return options


def list_queue_options(tenant_id: str) -> list[dict[str, str]]:
    """Return review queue options as ``[{"id", "name"}]`` for a tenant (empty on failure).

    The Reviews service answers a service principal with every queue's id and name,
    whether or not anyone is a member, so a pipeline author can route a node's reviews to
    any queue (``GET /reviews/queues``).
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning empty queue options")
        return []
    options: list[dict[str, str]] = []
    for item in _all_items(f"{ServicePaths.REVIEWS}/queues", tenant_id):
        if not isinstance(item, dict):
            continue
        queue_id = item.get("queueId") or item.get("queue_id")
        if queue_id:
            options.append({"id": str(queue_id), "name": str(item.get("name") or queue_id)})
    return options


def list_user_options(tenant_id: str) -> list[dict[str, str]]:
    """Return user options as ``[{"id", "name"}]`` for a tenant (empty on failure)."""
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning empty user options")
        return []
    options: list[dict[str, str]] = []
    for item in _all_items(ServicePaths.USERS, tenant_id):
        if not isinstance(item, dict):
            continue
        user_id = item.get("userId") or item.get("id") or item.get("user_id") or item.get("sub")
        email = item.get("email")
        given = item.get("givenName") or item.get("given_name") or ""
        family = item.get("familyName") or item.get("family_name") or ""
        display = f"{given} {family}".strip() or email or user_id
        label = f"{display} ({email})" if email and display != email else str(display)
        if user_id:
            options.append({"id": str(user_id), "name": label})
    return options
