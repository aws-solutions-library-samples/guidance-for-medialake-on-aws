"""DELETE /permissions/<ps_id> — Soft-delete (archive) a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository
from infra.tenant_admins import tenant_admins_or_none

from shared_utilities import get_current_context, no_content_response

tracer = Tracer()


@app.delete("/permissions/<ps_id>")
@tracer.capture_method
def delete_permission_set(ps_id: str):
    """Soft-delete a permission set by archiving it.

    Sets status to archived with archivedAt and scheduledPurgeAt (now + 90 days).
    System/platform sets can be archived only by a platform-authority holder;
    the service enforces that guard and raises 403 FORBIDDEN for a tenant actor
     — the route no longer eagerly blocks with a 400.
    """
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository(), admins=tenant_admins_or_none())
    service.archive_permission_set(ctx.tenant_id, ps_id, ctx.user_id, actor_scopes=ctx.permissions)

    return no_content_response()
