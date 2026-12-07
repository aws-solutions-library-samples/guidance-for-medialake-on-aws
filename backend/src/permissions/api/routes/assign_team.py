"""POST /permissions/<ps_id>/teams — Assign a team to a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from models import AssignTeamRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.post("/permissions/<ps_id>/teams")
@tracer.capture_method
def assign_team(ps_id: str):
    """Assign a team to a permission set.

    Validates the set exists, enforces the platform self-escalation guard (the
    assigner must already hold any ``platform.*`` scope the set grants),
    then creates the assignment. Team members' effective grants pick up the
    set's capabilities by the next token refresh (permission propagation).
    """
    ctx = get_current_context()
    body = parse_request_body(app, AssignTeamRequest)

    service = PermissionsService(repository=PermissionsRepository())
    service.assign_team(
        tenant_id=ctx.tenant_id,
        ps_id=ps_id,
        team_name=body.team_name,
        user_id=ctx.user_id,
        # Platform self-escalation guard: the assigner
        # must already hold each platform.* scope the set grants, else 403. A
        # tenant admin (*:*) cannot assign a platform-scoped set to a team.
        assigner_scopes=ctx.permissions,
    )

    return json_response(
        data={
            "permissionSetId": ps_id,
            "teamName": body.team_name,
            "assignedBy": ctx.user_id,
        },
        status_code=201,
    )
