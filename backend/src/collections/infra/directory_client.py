"""Cross-service directory client — users and teams available to share with.

Why this exists at all
----------------------

The share dialog needs a list of people and teams to pick from. The obvious
implementation is for the browser to call ``GET /users`` and ``GET /teams``
directly, and that is wrong: those routes require the tenant-wide ``users:list``
and ``teams:list`` capabilities, which are **administrative**. Sharing a
collection requires ``collections.members:add``. The two are unrelated, so a
perfectly authorised collection owner who is not a user administrator gets a 403
and an empty picker — able to share, unable to see anyone to share with.

So the read happens **here**, on the service's own identity: the caller needs
only their collection permission, and the Collections Service performs the
directory read on their behalf over SigV4. That is the same pattern the Teams
Service uses for its add-member picker, and the Nodes Service for its
allowedUsers/allowedTeams dropdowns — see the ``_seed_service_registry`` comments
in ``infra/stacks/api_stack.py``, where the capability ceiling for
``collections-service`` is declared.

What it deliberately does NOT do
--------------------------------

It returns **only** what a picker needs: an id, a display name, and an email for
disambiguating two people with the same name. No roles, no group membership, no
tenant metadata, no permission sets. A directory read performed with elevated
service authority must hand back the smallest possible projection, or it becomes
a way to enumerate more than the caller could ever see themselves.

Failures degrade to an empty list rather than failing the request. A directory
that cannot be reached should leave the picker empty and the rest of the
collection screen working, not 500 the page.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

#: Identifies this service to the authorizer's IAM strategy, which normalises it
#: to ``collections-service`` and looks up that identity's ``allowedActions``.
#: REQUEST authorizers do not receive the caller's IAM userArn, so without this
#: header the signed call cannot be attributed and fails closed.
_SOURCE_SERVICE = "CollectionsService"

#: Directory reads are a picker convenience. A slow identity service must not
#: hold the share dialog open.
_TIMEOUT_SECONDS = 5

#: Cap on principals returned per kind. A picker with typeahead does not need the
#: whole tenant, and an unbounded response would be paid for on every collection
#: open — this endpoint is fetched eagerly.
MAX_PRINCIPALS = 500

#: Page sizes to REQUEST, and the reason they are explicit.
#:
#: Both list routes have small defaults — ``GET /users`` defaults to 20 and
#: ``GET /teams`` to 50 — so sending no page size silently limited the picker to the
#: first 20 people in the tenant. Typeahead then filtered those 20 client-side, and
#: searching for anyone else found nothing with no indication why. The numbers are the
#: documented maxima each route accepts: /teams validates ``le=100``, and /users pages
#: Cognito, whose ListUsers returns at most 60 per call.
_USERS_PAGE_SIZE = 60
_TEAMS_PAGE_SIZE = 100

#: Bound on internal round-trips per kind. This endpoint is fetched eagerly on every
#: collection open, so an unbounded follow-the-cursor loop would turn one navigation
#: into an unpredictable number of sequential service calls.
_MAX_PAGES = 4


def _signed_get(url: str, tenant_id: str) -> dict[str, Any] | None:
    """Perform a SigV4-signed internal GET, or return None on any failure."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": _SOURCE_SERVICE,
    }

    try:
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

        request = urllib.request.Request(  # noqa: S310  # nosec B310
            url,
            headers=dict(aws_request.headers),
            method="GET",
        )
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # Includes HTTPError (a URLError subclass): a 403 here means this service's
        # registry identity lacks the capability, which is a deployment problem, not
        # a caller problem — so it must not surface as the caller's failure.
        logger.warning("Internal directory read failed", extra={"url": url, "error": str(exc)})
        return None


def _next_cursor(payload: dict[str, Any] | None) -> str | None:
    """Next-page cursor from the standard envelope, if any."""
    if not payload:
        return None
    data = payload.get("data")
    if isinstance(data, dict):
        pagination = data.get("pagination")
        if isinstance(pagination, dict):
            cursor = pagination.get("nextCursor")
            return str(cursor) if cursor else None
    return None


def _collect(
    service_path: str, tenant_id: str, page_size: int, page_size_param: str = "pageSize"
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch up to :data:`MAX_PRINCIPALS` rows, following the cursor.

    Returns the rows and whether more remain beyond what was collected, so the caller
    can tell the user the list is partial instead of letting a search quietly miss
    someone.
    """
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    truncated = False

    for _ in range(_MAX_PAGES):
        query = f"?{page_size_param}={page_size}"
        if cursor:
            # The two services name the cursor differently — /users reads ``nextToken``
            # (it pages Cognito), /teams reads ``cursor``. Both are sent because an
            # unrecognised query parameter is ignored, whereas guessing wrong here
            # silently restarts from page one and loops on the same first page.
            encoded = quote(cursor, safe="")
            query += f"&cursor={encoded}&nextToken={encoded}"
        payload = _signed_get(f"{service_url(service_path)}{query}", tenant_id)
        page = _items(payload)
        rows.extend(page)
        cursor = _next_cursor(payload)
        if len(rows) >= MAX_PRINCIPALS:
            truncated = truncated or cursor is not None
            break
        if not cursor:
            break
    else:
        # Loop ran to the page bound with a cursor still outstanding.
        truncated = cursor is not None

    if cursor and len(rows) >= MAX_PRINCIPALS:
        truncated = True
    return rows[:MAX_PRINCIPALS], truncated or (len(rows) > MAX_PRINCIPALS)


def _items(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract a list payload from either envelope shape the services return.

    The paginated list envelope nests under ``data.items``; simpler routes return
    ``data`` as the list itself. Reading only one shape silently yields an empty
    picker against a service that uses the other.
    """
    if not payload:
        return []
    data = payload.get("data")
    if isinstance(data, dict):
        items = data.get("items")
        return items if isinstance(items, list) else []
    if isinstance(data, list):
        return data
    items = payload.get("items")
    return items if isinstance(items, list) else []


def _display_name(user: dict[str, Any]) -> str:
    """Best available human name, never an opaque id.

    A picker showing a raw id is unusable, which is the whole reason this endpoint
    exists — so the email is the floor, not the user id.
    """
    given = (user.get("givenName") or "").strip()
    family = (user.get("familyName") or "").strip()
    full = f"{given} {family}".strip()
    if full:
        return full
    for key in ("displayName", "name", "username", "email"):
        value = (user.get(key) or "").strip()
        if value:
            return value
    return str(user.get("userId") or "")


def list_shareable_users(tenant_id: str) -> tuple[list[dict[str, str]], bool]:
    """Users in this tenant that a collection can be shared with.

    Returns the users and whether the directory was truncated.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning no users")
        return [], False

    rows, truncated = _collect(ServicePaths.USERS, tenant_id, _USERS_PAGE_SIZE)
    users: list[dict[str, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        user_id = str(item.get("userId") or item.get("id") or "").strip()
        if not user_id:
            # Without an id there is nothing to share with; a nameless row in the
            # picker would produce a request that cannot succeed.
            continue
        users.append(
            {
                "id": user_id,
                "name": _display_name(item),
                "email": str(item.get("email") or "").strip(),
            }
        )
    return users, truncated


def list_shareable_teams(tenant_id: str) -> tuple[list[dict[str, str]], bool]:
    """Teams in this tenant that a collection can be shared with.

    Returns the teams and whether the directory was truncated.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning no teams")
        return [], False

    rows, truncated = _collect(ServicePaths.TEAMS, tenant_id, _TEAMS_PAGE_SIZE)
    teams: list[dict[str, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        team_id = str(item.get("teamId") or item.get("id") or "").strip()
        if not team_id:
            continue
        teams.append(
            {
                "id": team_id,
                "name": str(item.get("name") or item.get("teamName") or team_id).strip(),
            }
        )
    return teams, truncated
