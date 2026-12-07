"""Team names for the profile page, from the Teams API over the signed API.

The token carries the user's team ids (``custom:teams``) and nothing else, so the
profile showed ids title-cased ("Team A1B2C3D4"). The names belong to the Teams
domain, so they are read through ``GET /teams?memberId={user}``, which returns that
user's active teams in the tenant. The call is signed as ``users-service``, which
holds ``teams:list`` (``_seed_service_registry`` in ``infra/stacks/api_stack.py``),
and the Users Lambda has ``execute-api:Invoke`` on ``GET /teams``.

Degrades, never fails: any failure returns ``None`` and the caller shows the ids.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

from infra.tenant_display_client import TenantDisplayClient

logger = Logger(child=True)

_SOURCE_SERVICE = "users-service"
_TIMEOUT_SECONDS = 3.0


def member_team_names(
    tenant_id: str, user_id: str, *, transport: Any = None
) -> dict[str, str] | None:
    """``{team_id: name}`` for the user's active teams in ``tenant_id``, or None."""
    endpoint = (os.environ.get("PLATFORM_API_BASE_URL", "") or "").rstrip("/")
    if not endpoint or not tenant_id or not user_id:
        return None
    url = f"{endpoint}/teams?memberId={quote(user_id, safe='')}"
    headers = {"X-Source-Service": _SOURCE_SERVICE, "X-Tenant-ID": tenant_id}
    try:
        status, payload = (transport or TenantDisplayClient._signed_get)(
            url, headers, _TIMEOUT_SECONDS
        )
    except Exception as exc:  # noqa: BLE001 — a name lookup never fails the profile
        logger.warning("Team name lookup failed", extra={"error": str(exc)})
        return None
    if status != 200 or not isinstance(payload, dict):
        logger.warning("Team name lookup returned non-200", extra={"status_code": status})
        return None
    body = payload.get("data", payload)
    items = body.get("items", []) if isinstance(body, dict) else []
    names: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        team_id = item.get("teamId") or item.get("id")
        name = item.get("name")
        if isinstance(team_id, str) and isinstance(name, str) and name:
            names[team_id] = name
    return names
