"""POST /entity-views/<entity_type_id>/rollback — re-promote a prior version.

Body: ``{version}`` — the lifecycle ``VERSION#{n}`` to re-promote. Rollback
does NOT mint a new VERSION row: it writes a new ACTIVE snapshot from the
target version's stored body, so the pointer's ``version`` is the target's
number and history stays linear.

The target body is re-validated STRUCTURALLY before the swap. Rollback
deliberately does NOT run the semantic publish gate as a BLOCK: the design says
a stale target "activates flagged, never silently", and refusing the rollback
would remove the operator's recovery path at exactly the moment they are using it
— the published view is already wrong, which is why they are rolling back. The
FLAGS carrier row that records the staleness belongs to the drift plane (the revalidation
worker owns that row), so writing half of it here would be dead plumbing. Emits ``EntityViewRolledBack`` (identifiers only)
with supersede fields when a prior ACTIVE was replaced.
"""

import rbac
from domain.errors import ViewDefinitionValidationError, ViewNotFoundError
from domain.events import make_view_lifecycle_event
from domain.view_definitions import (
    build_active_row,
    detect_superseded_version,
    scope_for_partition,
    validate_definition,
)
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import writable_partition_for_request

from models import RollbackRequest, ViewLifecycleResponse
from shared_utilities import json_response, parse_request_body, publish_event, utc_iso

_repository = ViewsRepository()


@app.post("/entity-views/<entity_type_id>/rollback")
@tracer.capture_method
def rollback_view(entity_type_id: str):
    """Re-promote the target version as the new ACTIVE snapshot. Returns 200.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when the target version row
            does not exist.
        ViewDefinitionValidationError: 400 (ENTITYVIEW-001) when the stored
            target body no longer passes structural validation.
    """
    ctx = rbac.require_permission(rbac.PERM_PUBLISH)
    # No definition body, so the partition comes from the ``?scope=`` selector
    # absent/``tenant`` is unchanged behaviour.
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)
    req = parse_request_body(app, RollbackRequest)

    target = _repository.get_version(partition_tenant_id, entity_type_id, req.version)
    if target is None:
        raise ViewNotFoundError(
            f"No published version {req.version} exists for entity type '{entity_type_id}'"
        )

    definition = target.get("definition") or {}
    errors = validate_definition(definition)
    if errors:
        raise ViewDefinitionValidationError(
            f"Version {req.version} failed structural validation; rollback refused",
            errors=[e.to_dict() for e in errors],
        )

    # Rolling back to the CURRENTLY ACTIVE version is deliberately allowed:
    # re-promotion is an idempotent-ish "re-pin this version" — it refreshes
    # published_by/published_at, and the event carries
    # version == superseded_version, which consumers can interpret as a re-pin.
    prior_active = _repository.get_active(partition_tenant_id, entity_type_id)

    scope = scope_for_partition(partition_tenant_id)
    actor = ctx.user_id or ctx.principal_id
    _repository.put_active(
        partition_tenant_id,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=definition,
            version=req.version,
            published_by=actor,
            published_at=utc_iso(),
        ),
    )

    superseded_version = detect_superseded_version(prior_active)
    superseded_author = None
    if superseded_version is not None:
        prior_version_row = _repository.get_version(
            partition_tenant_id, entity_type_id, superseded_version
        )
        superseded_author = (prior_version_row or {}).get("created_by")

    publish_event(
        make_view_lifecycle_event(
            "rolled_back",
            tenant_id=partition_tenant_id,
            entity_type_id=entity_type_id,
            scope=scope,
            version=req.version,
            performed_by=actor,
            superseded_version=superseded_version,
            superseded_author=superseded_author,
            # The human this publish was performed FOR. `publish_event` overwrites
            # `performed_by` with the transport principal, so a Templates import
            # attributes as `service:templates-service` and the supersede bridge could
            # not tell a re-adopt from someone else's publish — it notified the very
            # admin who pressed the button. Dropped when it equals `performed_by`.
            acting_user=actor,
        )
    )

    return json_response(
        ViewLifecycleResponse(entity_type_id=entity_type_id, scope=scope, version=req.version)
    )
