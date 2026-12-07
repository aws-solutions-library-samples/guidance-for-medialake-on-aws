"""DELETE /teams/{teamId} — Delete a team."""

import os

from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository
from infra.tenant_admins import tenant_admins_or_none

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository, admins=tenant_admins_or_none())


@app.delete("/teams/<team_id>")
@tracer.capture_method
def delete_team(team_id: str):
    """Delete team."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    team = service.delete_team(team_id, ctx.user_id)
    return json_response(team.to_api_response())
