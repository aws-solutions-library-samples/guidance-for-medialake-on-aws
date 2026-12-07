"""PATCH /teams/{teamId}/permission-sets — Update team permission sets."""

import os

from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from models import UpdatePermissionSetsBody
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository)


@app.patch("/teams/<team_id>/permission-sets")
@tracer.capture_method
def update_permission_sets(team_id: str):
    """Update team permission sets."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    request = parse_request_body(app, UpdatePermissionSetsBody)
    permission_set_ids = request.permission_set_ids
    team = service.update_permission_sets(team_id, permission_set_ids, ctx.user_id)
    return json_response(team.to_api_response())
