"""POST /entity-views/<entity_type_id>/archive — atomically remove ACTIVE.

Archive is the verb that takes a published view out of service: a conditional
delete of the ACTIVE pointer (exists-guarded, so racing archives cannot both
report success). The type re-resolves down the resolution ladder afterwards
(``get_active`` → ``None``); the VERSION history is untouched — rollback
re-promotes from it. There is deliberately NO delete route for ACTIVE:
archive is how an active view goes away (delete stays draft-only).

Emits ``EntityViewArchived`` (identifiers only) carrying the archived
version.
"""

import rbac
from domain.events import make_view_lifecycle_event
from domain.view_definitions import scope_for_partition
from handler import app, logger, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import writable_partition_for_request

from models import ViewLifecycleResponse
from shared_utilities import json_response, publish_event

_repository = ViewsRepository()


def _usable_version(row: dict) -> int | None:
    """The removed row's lifecycle version, or ``None`` when it has no usable
    one (missing/None/non-numeric/below 1 — hand-seeded or installer rows)."""
    try:
        version = int(row.get("version"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return version if version >= 1 else None


@app.post("/entity-views/<entity_type_id>/archive")
@tracer.capture_method
def archive_view(entity_type_id: str):
    """Remove the ACTIVE pointer and emit the event. Returns 200.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when no active view exists —
            idempotent-safe: the loser of an archive race gets this, never a
            false success.
    """
    ctx = rbac.require_permission(rbac.PERM_PUBLISH)
    # No definition body, so the partition comes from the ``?scope=`` selector
    # absent/``tenant`` is unchanged behaviour.
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)

    removed = _repository.archive_active(partition_tenant_id, entity_type_id)

    scope = scope_for_partition(partition_tenant_id)
    version = _usable_version(removed)
    if version is None:
        # The event contract requires version >= 1 — a hand-seeded/installer
        # ACTIVE without a usable version would ship a contract-violating
        # event. Skip emission; the HTTP response still reports the archive
        # (the wire response is not the event contract).
        logger.warning(
            "Archived ACTIVE row has no usable version; skipping event emission",
            entity_type_id=entity_type_id,
            stored_version=removed.get("version"),
        )
    else:
        publish_event(
            make_view_lifecycle_event(
                "archived",
                tenant_id=partition_tenant_id,
                entity_type_id=entity_type_id,
                scope=scope,
                version=version,
                performed_by=ctx.user_id or ctx.principal_id,
            )
        )

    return json_response(
        ViewLifecycleResponse(entity_type_id=entity_type_id, scope=scope, version=version or 0)
    )
