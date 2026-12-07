"""POST /teams — Create a team."""

import os

from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from models import CreateTeamRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository)


@app.post("/teams")
@tracer.capture_method
def create_team():
    """Create team."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    body = parse_request_body(app, CreateTeamRequest)
    team = service.create_team(body, ctx.user_id)
    return json_response(team.to_api_response(), status_code=201)
