"""DELETE /permissions/<ps_id>/teams/<team_name> — Unassign a team from a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository
from infra.tenant_admins import tenant_admins_or_none

from shared_utilities import get_current_context, no_content_response

tracer = Tracer()


@app.delete("/permissions/<ps_id>/teams/<team_name>")
@tracer.capture_method
def unassign_team(ps_id: str, team_name: str):
    """Unassign a team from a permission set.

    Validates the permission set exists, then deletes the assignment record.
    """
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository(), admins=tenant_admins_or_none())

    # Verify the permission set exists (raises NotFoundError if not)
    service.get_permission_set(ctx.tenant_id, ps_id)

    service.unassign_team(
        tenant_id=ctx.tenant_id,
        ps_id=ps_id,
        team_name=team_name,
    )

    return no_content_response()
