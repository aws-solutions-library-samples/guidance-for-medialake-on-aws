"""GET /permissions/<ps_id>/teams — List teams assigned to a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/permissions/<ps_id>/teams")
@tracer.capture_method
def list_ps_teams(ps_id: str):
    """List all teams assigned to a permission set.

    Uses GSI2 to query teams for the given permission set.
    """
    ctx = get_current_context()

    repo = PermissionsRepository()
    service = PermissionsService(repository=repo)

    # Verify the permission set exists (raises NotFoundError if not)
    service.get_permission_set(ctx.tenant_id, ps_id)

    teams = repo.query_teams_for_permission_set(ctx.tenant_id, ps_id)

    return json_response(
        data={
            "permissionSetId": ps_id,
            "teams": teams,
        },
    )
