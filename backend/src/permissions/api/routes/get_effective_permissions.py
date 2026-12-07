"""GET /permissions/<ps_id>/effective — Get effective (resolved) permissions for a permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/permissions/<ps_id>/effective")
@tracer.capture_method
def get_effective_permissions(ps_id: str):
    """Get the effective permissions for a permission set.

    Returns the permission set's permissions dict as the effective permissions.
    """
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository())
    ps = service.get_permission_set(ctx.tenant_id, ps_id)

    # Build the list of allowed permission strings
    allowed = sorted(key for key, value in ps.permissions.items() if value)

    return json_response(
        data={
            "permissionSetId": ps_id,
            "permissionSetName": ps.name,
            "effectivePermissions": allowed,
            "totalPermissions": len(allowed),
            # Metadata grants join the effective-permissions surface
            # so callers see the namespace-scoped metadata plane alongside the
            # coarse capability list. ``scopes`` omitted when absent (all scopes).
            "metadataGrants": [
                {
                    "actions": g.actions,
                    "namespaces": g.namespaces,
                    **({"scopes": g.scopes} if g.scopes is not None else {}),
                }
                for g in ps.metadata_grants
            ],
        },
    )
