"""GET /permissions/<ps_id>/users — List users assigned to a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/permissions/<ps_id>/users")
@tracer.capture_method
def list_ps_users(ps_id: str):
    """List all users assigned to a permission set.

    Uses GSI2 (filtered to USER principals) to query users for the given
    permission set.
    """
    ctx = get_current_context()

    repo = PermissionsRepository()
    service = PermissionsService(repository=repo)

    # Verify the permission set exists (raises NotFoundError if not)
    service.get_permission_set(ctx.tenant_id, ps_id)

    users = repo.query_principals_for_permission_set(ctx.tenant_id, ps_id, "USER")

    return json_response(
        data={
            "permissionSetId": ps_id,
            "users": users,
        },
    )
