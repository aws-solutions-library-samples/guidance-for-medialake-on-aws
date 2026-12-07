"""PUT /permissions/<ps_id>/restore — Restore an archived permission set."""

from aws_lambda_powertools import Tracer
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.models import PermissionSetStatus
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository
from serializers import serialize_permission_set

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.put("/permissions/<ps_id>/restore")
@tracer.capture_method
def restore_permission_set(ps_id: str):
    """Restore an archived permission set to active status."""
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository())
    ps = service.get_permission_set(ctx.tenant_id, ps_id)

    if ps.status != PermissionSetStatus.ARCHIVED:
        raise BadRequestError(f"Permission set {ps_id} is not archived")

    # System/platform sets can be restored only by a platform-authority holder;
    # the service raises 403 FORBIDDEN for a tenant actor (restore was
    # previously unprotected). Scopes come from the token context.
    # Returns the AUTHORITATIVE post-write set (re-read from the store) — serialize
    # THAT rather than synthesizing version = ps.version + 1 from the pre-write
    # snapshot, which drifted if the write path/increment differed.
    restored = service.restore_permission_set(
        ctx.tenant_id, ps_id, ctx.user_id, actor_scopes=ctx.permissions
    )

    return json_response(data=serialize_permission_set(restored))
