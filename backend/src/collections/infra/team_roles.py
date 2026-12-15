"""The caller's team roles, from the Teams service's per-team admin lookup.

The Teams store keeps a team admin on a separate ``ADMIN#`` row and has no other role, so a
user is ``admin`` of a team when ``GET /teams/{teamId}/admin-check`` says so and ``member`` of
every other team in their ``custom:teams`` claim. Collections never reads the Teams table.

Each lookup is a SigV4-signed call on this service's own identity. The answers are cached for
the life of one :class:`TeamsApiRoles` (one request), so a request that decides over several
collections asks once per team. A call that fails, times out or is refused leaves the team out
of the result, and the caller then treats it as ``member`` (fail closed).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlencode

from aws_lambda_powertools import Logger
from infra.signed_call import signed_get

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

#: Teams looked up per request. A caller in more teams than this has the rest as ``member``.
MAX_TEAMS = 25
#: Concurrent lookups. The calls are independent reads.
MAX_WORKERS = 8


class TeamsApiRoles:
    """:class:`domain.ports.TeamRoles` over the Teams service."""

    def __init__(
        self,
        *,
        fetch: Callable[[str, str], dict[str, Any] | None] = signed_get,
        configured: Callable[[], bool] = base_url_configured,
    ) -> None:
        self._fetch = fetch
        self._configured = configured
        #: ``(tenant, user, team)`` to role, or ``None`` when the lookup failed.
        self._cache: dict[tuple[str, str, str], str | None] = {}

    def roles(self, tenant_id: str, user_id: str, team_ids: Sequence[str]) -> dict[str, str]:
        teams = list(dict.fromkeys(t for t in team_ids if t))[:MAX_TEAMS]
        if not teams or not tenant_id or not user_id or not self._configured():
            return {}
        missing = [t for t in teams if (tenant_id, user_id, t) not in self._cache]
        if missing:
            with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(missing))) as pool:
                answers = list(pool.map(lambda t: self._lookup(tenant_id, user_id, t), missing))
            for team_id, role in zip(missing, answers, strict=True):
                self._cache[(tenant_id, user_id, team_id)] = role
        found = ((t, self._cache.get((tenant_id, user_id, t))) for t in teams)
        return {t: role for t, role in found if role}

    def _lookup(self, tenant_id: str, user_id: str, team_id: str) -> str | None:
        """``admin`` or ``member``; ``None`` when the Teams service could not answer."""
        try:
            url = service_url(ServicePaths.TEAMS, f"/{quote(team_id, safe='')}/admin-check")
            query = urlencode({"tenantId": tenant_id, "userId": user_id})
            payload = self._fetch(f"{url}?{query}", tenant_id)
        except Exception:  # noqa: BLE001 - a failed lookup never raises a role
            logger.warning("Team role lookup failed", extra={"team_id": team_id})
            return None
        if not isinstance(payload, dict):
            return None
        data = payload.get("data", payload)
        if not isinstance(data, dict) or not isinstance(data.get("isAdmin"), bool):
            return None
        return "admin" if data["isAdmin"] else "member"
