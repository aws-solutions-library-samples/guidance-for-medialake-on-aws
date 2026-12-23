"""GET /teams/{teamId} — Get a single team."""

import os

from agents_service_guard import refuse_scoped_service_callers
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


@app.get("/teams/<team_id>")
@tracer.capture_method
def get_team(team_id: str):
    """Get single team."""
    refuse_scoped_service_callers()
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    team = service.get_team(team_id)
    return json_response(team.to_api_response())
