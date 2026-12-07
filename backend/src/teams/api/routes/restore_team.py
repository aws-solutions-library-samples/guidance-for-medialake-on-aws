"""POST /teams/{teamId}/restore — Restore a soft-deleted team."""

import os

from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository)


@app.post("/teams/<team_id>/restore")
@tracer.capture_method
def restore_team(team_id: str):
    """Restore a soft-deleted team."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    team = service.restore_team(team_id, ctx.user_id)
    return json_response(team.to_api_response())
