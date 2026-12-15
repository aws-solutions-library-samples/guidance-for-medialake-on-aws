"""Universal mentionable-directory client.

Fetches tenant principals (users now, teams in the fast-follow) for @mention
pickers, from the Users/Teams services via SigV4-signed internal calls. Shared
so ANY picker — comments, sharing, future features — resolves people the same
way, on the calling service's own identity (a commenter who is not a user admin
can still see people to mention; the privileged directory read happens here).

Returns ``MentionCandidate`` rows ``{kind, id, displayName, secondary}``.
Failures degrade to an empty list (never raise): a directory hiccup must not
500 the picker.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)


@dataclass(frozen=True)
class MentionCandidate:
    """One mentionable principal for a picker."""

    kind: str  # "user" | "team"
    id: str
    display_name: str
    secondary: str = ""  # email/handle, optional

    def to_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "id": self.id,
            "displayName": self.display_name,
            "secondary": self.secondary,
        }


def _user_display_name(u: dict[str, Any]) -> str:
    name = f"{u.get('givenName', '')} {u.get('familyName', '')}".strip()
    return name or u.get("email", "") or u.get("userId", "")


def _signed_get(url: str, *, tenant_id: str, source_service: str) -> dict[str, Any] | None:
    """SigV4-signed internal GET to a platform service. None on any failure."""
    if not base_url_configured():
        logger.warning("Platform API base URL not set; directory returns empty")
        return None

    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        # REQUEST authorizers don't receive the caller's IAM userArn; the
        # authorizer resolves the calling service from this trusted header
        # (network access is already gated by execute-api:Invoke).
        "X-Source-Service": source_service,
    }
    try:
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        raw = BotocoreSession().get_credentials()
        if raw is None:
            logger.error("No AWS credentials for SigV4 signing")
            return None
        sign_platform_request(
            aws_request,
            credentials=raw.get_frozen_credentials(),
            region=os.environ.get("AWS_REGION", "us-east-1"),
        )
        req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
        resp = urllib.request.urlopen(req, timeout=10)  # nosec B310
        return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # A team or user that is gone (or never was) is data, not a failure of the call.
            logger.warning("Directory entry not found", extra={"url": url})
            return None
        logger.error("Directory service call failed", extra={"url": url, "error": str(e)})
        return None
    except Exception as e:
        logger.error("Directory service call failed", extra={"url": url, "error": str(e)})
        return None


def _service_url_or_none(service_path: str, sub_path: str = "") -> str | None:
    """Resolve an internal service URL, or ``None`` when unreachable.

    ``service_url`` RAISES when ``PLATFORM_API_BASE_URL`` is unset. This module
    promises to degrade to an empty result rather than raise, and its callers sit
    on request paths that must not fail because a directory lookup is
    unavailable (a comment write must never 500 because names could not be
    resolved), so the raise is contained here.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; directory returns empty")
        return None
    try:
        return service_url(service_path, sub_path)
    except Exception as e:
        logger.error("Could not resolve service URL", extra={"error": str(e)})
        return None


def list_tenant_users(tenant_id: str, *, source_service: str) -> list[dict[str, Any]]:
    """Fetch tenant users from the Users Service (``data.items``)."""
    url = _service_url_or_none(ServicePaths.USERS)
    if not url:
        return []
    body = _signed_get(url, tenant_id=tenant_id, source_service=source_service)
    if not body:
        return []
    data = body.get("data", {})
    users = data if isinstance(data, list) else (data.get("items") or data.get("users") or [])
    return [u for u in users if u.get("userId")]


def list_tenant_teams(tenant_id: str, *, source_service: str) -> list[dict[str, Any]]:
    """Fetch tenant teams from the Teams Service (``data.items``)."""
    url = _service_url_or_none(ServicePaths.TEAMS)
    if not url:
        return []
    body = _signed_get(url, tenant_id=tenant_id, source_service=source_service)
    if not body:
        return []
    data = body.get("data", {})
    teams = data if isinstance(data, list) else (data.get("items") or data.get("teams") or [])
    return [t for t in teams if t.get("teamId")]


def list_team_member_ids(tenant_id: str, team_id: str, *, source_service: str) -> list[str]:
    """Resolve a team to its member user ids (``GET /teams/{id}/members``).

    Used by the mention notification fan-out to expand a team mention into the
    users it should notify. Failures degrade to an empty list.
    """
    url = _service_url_or_none(ServicePaths.TEAMS, f"/{team_id}/members")
    if not url:
        return []
    body = _signed_get(url, tenant_id=tenant_id, source_service=source_service)
    if not body:
        return []
    data = body.get("data", {})
    members = data if isinstance(data, list) else (data.get("items") or data.get("members") or [])
    ids: list[str] = []
    for m in members:
        uid = m.get("userId") or m.get("memberId") or m.get("id")
        if uid:
            ids.append(uid)
    return ids


def list_tenant_admin_ids(tenant_id: str, *, source_service: str) -> list[str] | None:
    """The tenant's active administrators (``GET /permissions/tenant-admins``).

    Unlike the lookups above this one does NOT degrade a failure to an empty list:
    ``None`` means the lookup failed (no base URL, a refused or failed call, an
    unreadable answer), and ``[]`` means the tenant has no active administrator. A
    caller that must not silently skip the people it exists to tell (a notification
    to administrators) retries on ``None``.
    """
    url = _service_url_or_none(ServicePaths.PERMISSIONS, "/tenant-admins")
    if not url:
        return None
    body = _signed_get(url, tenant_id=tenant_id, source_service=source_service)
    if not body:
        return None
    data = body.get("data")
    ids = data.get("userIds") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        return None
    return [i for i in ids if isinstance(i, str) and i]


def search_mentionable(
    tenant_id: str,
    *,
    query: str = "",
    kind: str = "user",
    limit: int = 20,
    source_service: str,
) -> list[MentionCandidate]:
    """Search mentionable principals in the tenant, filtered by ``query``.

    ``kind`` selects the principal type: ``user`` (default), ``team``, or ``all``
    (users + teams). Team resolution lists tenant teams and matches on
    name; user resolution matches on name/email.
    """
    q = (query or "").strip().lower()
    candidates: list[MentionCandidate] = []

    if kind in ("user", "all"):
        for u in list_tenant_users(tenant_id, source_service=source_service):
            name = _user_display_name(u)
            email = u.get("email", "")
            if q and q not in name.lower() and q not in email.lower():
                continue
            candidates.append(
                MentionCandidate(kind="user", id=u["userId"], display_name=name, secondary=email)
            )

    if kind in ("team", "all"):
        for tm in list_tenant_teams(tenant_id, source_service=source_service):
            name = tm.get("name") or tm.get("teamId") or ""
            if q and q not in name.lower():
                continue
            candidates.append(
                MentionCandidate(
                    kind="team",
                    id=tm["teamId"],
                    display_name=name,
                    secondary=tm.get("description", "") or "",
                )
            )

    candidates.sort(key=lambda c: c.display_name.lower())
    return candidates[: max(0, limit)]
