"""DELETE /entity-views/<entity_type_id>/draft — discard the draft.

Deletes the DRAFT row only (published versions and the ACTIVE pointer are
lifecycle concerns). The caller's tenant partition by default, so a
cross-tenant delete is structurally impossible; the reserved SYSTEM partition is
addressable only through the ``?scope=platform`` selector behind the
service-write-only fence (``definition_gate``). Gated on the
dedicated ``entity-views:delete`` action — matching the edge
authorizer's DELETE mapping, so a delete-only grant works and an update-only
grant does not.
"""

import rbac
from domain.errors import ViewNotFoundError
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import writable_partition_for_request

from shared_utilities import no_content_response

_repository = ViewsRepository()


@app.delete("/entity-views/<entity_type_id>/draft")
@tracer.capture_method
def delete_draft(entity_type_id: str):
    """Delete the tenant's draft for this entity type. Returns 204.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when no draft exists.
    """
    ctx = rbac.require_permission(rbac.PERM_DELETE)
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)

    if not _repository.delete_draft(partition_tenant_id, entity_type_id):
        raise ViewNotFoundError(f"No draft exists for entity type '{entity_type_id}'")

    return no_content_response()
