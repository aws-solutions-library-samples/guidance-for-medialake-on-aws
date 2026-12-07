"""Teams agents read routes.

The teams domain owns three service-only read routes the agents service calls in
place of its direct table reads (this makes a teams API
contract with the agents service as a registered consumer):

  * ``GET  /teams/<team_id>/admin-check``  — is ``userId`` a per-team admin?
  * ``POST /teams/keep-existing``          — keep the teams that exist, with names
  * ``GET  /teams/<team_id>/member-ids``   — a team's member user ids, paged (≤50)

They are served by ``/teams/{proxy+}`` and authorized by the shared custom
authorizer's IAM strategy against the caller's seeded ceiling.
``agents_service_guard.require_agents_service_principal`` then requires the
authorizer's service identity (``agents-api`` for all three; ``agents-interceptor``
for keep-existing only, branch B, when enabled) and a tenant equal to the
declared ``tenantId`` parameter, and installs the service request context. Route
code then reads the tenant ONLY through ``get_current_context()`` and the
repository is scoped to it, so
a tenant mismatch simply finds nothing: an unknown team is not kept, and a
non-member is not an admin.
"""

import os

from agents_service_guard import require_agents_service_principal
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from handler import app, tracer
from infra.repositories import TeamsRepository

from models import KeepExistingTeamsRequest
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]

# At most 50 member ids per call.
_MAX_MEMBER_PAGE = 50


def _raw_event() -> dict:
    """The raw API Gateway event for the in-flight request (``{}`` off-request).

    Off-request (unit tests calling a handler directly), the guard finds a
    pre-installed service context and returns early without reading the event.
    """
    current = getattr(app, "current_event", None)
    return getattr(current, "raw_event", {}) if current is not None else {}


def _repo() -> TeamsRepository:
    """Teams repository scoped to the context tenant (never a body field)."""
    ctx = get_current_context()
    return TeamsRepository(TABLE_NAME, ctx.tenant_id)


@app.get("/teams/<team_id>/admin-check")
@tracer.capture_method
def check_team_admin(team_id: str, user_id: str = Query(default="", alias="userId")):
    """Return whether ``userId`` holds a per-team admin grant for ``teamId``.

    The existence of the ``TENANT#{t}#TEAM#{id} / ADMIN#{userId}`` row is the
    answer (``team_admin_row``). A tenant mismatch finds nothing → not admin.
    """
    require_agents_service_principal(_raw_event())
    repo = _repo()
    is_admin = repo.is_team_admin(team_id, user_id)
    return json_response({"teamId": team_id, "userId": user_id, "isAdmin": is_admin})


@app.post("/teams/keep-existing")
@tracer.capture_method
def keep_existing_teams():
    """Keep the teams from the request list that exist, with each kept team's name.

    Reads each ``TENANT#{t}#TEAM#{id} / METADATA`` row (``team_row``); a team
    whose row is absent (unknown, or another tenant's) is dropped. The
    answer carries ``teamName``.
    """
    require_agents_service_principal(_raw_event())
    body = parse_request_body(app, KeepExistingTeamsRequest)
    repo = _repo()

    kept: list[dict[str, str]] = []
    for team_id in body.team_ids:
        team = repo.get_team(team_id)
        if team is not None:
            kept.append({"teamId": team.team_id, "teamName": team.name})
    return json_response({"teams": kept})


@app.get("/teams/<team_id>/member-ids")
@tracer.capture_method
def list_member_ids(
    team_id: str,
    page_size: int = Query(default=_MAX_MEMBER_PAGE, ge=1, alias="pageSize"),
    cursor: str | None = Query(default=None),
):
    """List a team's member user ids, paged, at most 50 per call."""
    require_agents_service_principal(_raw_event())
    effective = page_size if isinstance(page_size, int) else _MAX_MEMBER_PAGE
    limit = min(effective, _MAX_MEMBER_PAGE)
    repo = _repo()
    members, next_token = repo.list_members(team_id, limit=limit, next_token=cursor)
    user_ids = [m.user_id for m in members]
    return paginated_response(
        items=user_ids,
        next_cursor=next_token,
        has_more=next_token is not None,
        page_size=limit,
        convert_case=False,
    )
