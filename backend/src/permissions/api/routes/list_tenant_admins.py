"""GET /permissions/tenant-admins — the tenant's active administrators.

A tenant administrator is an active member who holds ``*:*`` through their role, a
team or a direct grant (``shared_utilities.tenant_admins``, the directory the
last-admin rule uses). Services that must tell the administrators something (the
notifications bridges) ask here instead of reading the Users, Permissions and Teams
tables, which they do not own.

Registered before ``/permissions/<ps_id>`` so the static path wins.
"""

from aws_lambda_powertools import Tracer
from handler import app
from infra.tenant_admins import tenant_admins_or_none

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import DependencyUnavailableError

tracer = Tracer()


@app.get("/permissions/tenant-admins")
@tracer.capture_method
def list_tenant_admins():
    """List the user ids of the caller's tenant's active administrators, sorted."""
    ctx = get_current_context()
    admins = tenant_admins_or_none()
    if admins is None:
        raise DependencyUnavailableError(
            "tenant-admin-directory", "The tenant administrator directory is not configured"
        )
    return json_response(data={"userIds": sorted(admins.holders(ctx.tenant_id))})
