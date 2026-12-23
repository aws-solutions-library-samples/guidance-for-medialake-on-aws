"""Reading a team's members from a node.

``GET /teams/{id}/members`` (permission ``teams.members:list``), paged with
``pageSize`` (at most 100) and ``cursor`` (``pagination.nextCursor``). The client reads
every page, up to :data:`MAX_TEAM_MEMBERS`; a bigger team fails the step instead of being
cut short, because a partial member list reads as a whole one downstream.

Each member comes back as ``{"user_id"}``, plus ``"email"`` only when the caller asks for
it. Names and the add audit are dropped: a node passes on only what it was asked for.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.service_errors import error_for_response
from medialake_node_core.service_urls import ServicePaths, service_url

__all__ = ["MAX_TEAM_MEMBERS", "TeamTooLargeError", "list_team_members"]

_SERVICE = "Teams Service"

#: The most members one read returns (fixed in code, plan Q32).
MAX_TEAM_MEMBERS = 500

#: The route's largest page.
_PAGE_SIZE = 100


class TeamTooLargeError(NodePermanentError):
    """The team has more members than the cap. Not retried."""

    def __init__(self, team_id: str, cap: int) -> None:
        super().__init__(f"Team {team_id} has more than {cap} members.")
        self.team_id = team_id
        self.cap = cap


def list_team_members(
    http: Any,
    team_id: str,
    *,
    include_email: bool = False,
    max_members: int = MAX_TEAM_MEMBERS,
) -> list[dict[str, str]] | None:
    """Every member of ``team_id``, or ``None`` when the team does not exist (404).

    Raises:
        NodePermanentError: no ``http`` or ``team_id``, or ``max_members`` is not 1 to 500.
        TeamTooLargeError: the team has more than ``max_members`` members.
        ServiceCallError: any other non-2xx answer.
        NodeContractError: a page is not the paged list shape.
    """
    if http is None:
        raise NodePermanentError("Reading team members needs ctx.http; none is configured.")
    if not team_id:
        raise NodePermanentError("Reading team members needs a team id.")
    if isinstance(max_members, bool) or not 1 <= int(max_members) <= MAX_TEAM_MEMBERS:
        raise NodePermanentError(f"max_members must be 1 to {MAX_TEAM_MEMBERS}.")
    url = service_url(ServicePaths.TEAMS, f"/{quote(team_id, safe='')}/members")
    members: list[dict[str, str]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"pageSize": _PAGE_SIZE}
        if cursor:
            params["cursor"] = cursor
        response = http.get(url, params=params)
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 404:
            return None
        if not 200 <= status < 300:
            raise error_for_response(response, service=_SERVICE, action="listing team members")
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("items", []), list):
            raise NodeContractError("Teams Service answered a member page that is not a list.")
        for row in data.get("items") or []:
            if not isinstance(row, dict) or not row.get("userId"):
                continue
            member = {"user_id": str(row["userId"])}
            if include_email and row.get("email"):
                member["email"] = str(row["email"])
            members.append(member)
        if len(members) > max_members:
            raise TeamTooLargeError(team_id, max_members)
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        cursor = pagination.get("nextCursor")
        if not cursor:
            return members
