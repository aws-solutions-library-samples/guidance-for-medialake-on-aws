"""GET /entity-views/<entity_type_id> — one entity type's draft + active summary.

Reads the caller's tenant partition by default; ``?scope=platform`` reads the
reserved SYSTEM partition. No caller input ever names a partition
directly — the selector chooses between the caller's own and the one fixed
world-readable constant, which is the same pair resolution walks.

This read is deliberately **not** behind ``require_partition_writable``: a tenant
admin may legitimately introspect the platform default, and resolution already
serves them that body on every page open. Applying the write fence here would
break rung-2 introspection for every tenant while protecting nothing.

404 (ENTITYVIEW-006) when the type has neither a draft nor an active view —
this is the management read, NOT resolution (resolution never 404s; it
arrives with its own route and ladder in a later story).

The draft detail carries ``nextVersion`` (latest published version + 1) —
the server read model behind the editor's "Draft vN" display (wire naming:
``version`` = lifecycle int, ``revision`` = the draft occ token).
"""

import rbac
from domain.errors import ViewNotFoundError
from domain.view_definitions import next_version_number
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import readable_partition_for_request

from models import ViewDetailResponse, ViewDraftDetailResponse, ViewFlagsResponse
from shared_utilities import json_response

_repository = ViewsRepository()


@app.get("/entity-views/<entity_type_id>")
@tracer.capture_method
def get_view(entity_type_id: str):
    """Return the tenant's draft and active rows for this entity type.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when neither row exists.
    """
    ctx = rbac.require_any_permission(*rbac.READ_PERMISSIONS)
    partition_tenant_id = readable_partition_for_request(ctx.tenant_id)

    draft = _repository.get_draft(partition_tenant_id, entity_type_id)
    active = _repository.get_active(partition_tenant_id, entity_type_id)
    if draft is None and active is None:
        raise ViewNotFoundError(f"No view exists for entity type '{entity_type_id}'")

    next_version = None
    if draft is not None:
        # Rows without a numeric version (hand-seeded/installer) are skipped —
        # a bare int() over them would 500 the read.
        next_version = next_version_number(
            [
                int(row["version"])
                for row in _repository.list_versions(partition_tenant_id, entity_type_id)
                if isinstance(row.get("version"), int)
            ]
        )

    return json_response(
        ViewDetailResponse(
            entity_type_id=entity_type_id,
            draft=(
                ViewDraftDetailResponse.from_row(draft, next_version=next_version)
                if draft
                else None
            ),
            active=ViewDraftDetailResponse.from_row(active) if active else None,
            # The drift plane's last conclusion. ONE extra point-read on a
            # route that already makes two, and absent rather than empty when the view has
            # never been checked — "never checked" and "checked, clean" are different
            # facts and a surface that conflates them reports health it has not earned.
            #
            # The LIST route deliberately does NOT carry this. Joining it there would be a
            # point-read per item on a paginated query, and shaping "one row per entity
            # type with a flag column" is the management surface's own read problem
            # which will want a projection rather than a fan-out of gets.
            flags=(
                ViewFlagsResponse.from_row(flags_row)
                if (flags_row := _repository.get_flags(partition_tenant_id, entity_type_id))
                else None
            ),
        )
    )
