"""PATCH /teams/{teamId} — Update a team."""

import os

from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from models import UpdateTeamRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository)


@app.patch("/teams/<team_id>")
@tracer.capture_method
def update_team(team_id: str):
    """Update team — per-team admin dual-path.

    Allowed if the caller is a tenant/platform admin (holds ``teams:update`` via
    ``*:*`` / platform authority) OR holds a per-team ADMIN grant for THIS team.
    A team admin acting on a team they don't administer is denied (AC #2).
    """
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    if not ctx.has_permission("teams:update") and not service.is_team_admin(team_id, ctx.user_id):
        raise ForbiddenError("Updating this team requires tenant-admin or per-team admin authority")

    body = parse_request_body(app, UpdateTeamRequest)
    team = service.update_team(team_id, body, ctx.user_id)
    return json_response(team.to_api_response())
