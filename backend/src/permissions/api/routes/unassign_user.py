"""DELETE /permissions/<ps_id>/users/<user_id> — Unassign a user from a permission set."""

from aws_lambda_powertools import Tracer
from domain.models import PrincipalType
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository
from infra.tenant_admins import tenant_admins_or_none

from shared_utilities import get_current_context, no_content_response

tracer = Tracer()


@app.delete("/permissions/<ps_id>/users/<user_id>")
@tracer.capture_method
def unassign_user(ps_id: str, user_id: str):
    """Unassign a user from a permission set.

    Validates the permission set exists, then deletes the assignment record
    (idempotent delete). Tenant scoping comes from the request context.
    """
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository(), admins=tenant_admins_or_none())

    # Verify the permission set exists (raises NotFoundError if not)
    service.get_permission_set(ctx.tenant_id, ps_id)

    service.unassign_principal(
        tenant_id=ctx.tenant_id,
        ps_id=ps_id,
        principal_type=PrincipalType.USER,
        principal_id=user_id,
    )

    return no_content_response()
