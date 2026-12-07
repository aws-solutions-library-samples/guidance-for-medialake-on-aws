"""GET /permissions/teams/<team_id>/sets — permission sets assigned to a team.

The AUTHORITATIVE reverse lookup for "which permission sets does this team have",
read from the permissions-table assignment records (``TEAM_PS_ASSIGNMENT``) rather
than the teams-table ``assigned_permission_sets`` column, which is legacy metadata
the guarded assignment path no longer writes. The team console reads this so its
chips/count match the permission-set detail page.
"""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/permissions/teams/<team_id>/sets")
@tracer.capture_method
def list_team_sets(team_id: str):
    """List the permission-set ids currently assigned to a team (authoritative)."""
    ctx = get_current_context()

    repo = PermissionsRepository()
    # (service constructed for symmetry / future authorization hooks)
    PermissionsService(repository=repo)

    set_ids = repo.query_team_assignments(ctx.tenant_id, team_id)

    return json_response(
        data={
            "teamId": team_id,
            "permissionSetIds": set_ids,
        },
    )
