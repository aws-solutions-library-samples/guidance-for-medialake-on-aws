"""POST /entity-views/<entity_type_id>/publish — the atomic publish.

Publish = one ``TransactWriteItems``: mint the immutable ``VERSION#{n}`` row
(n = max existing + 1, from the DRAFT body), swap the ``ACTIVE`` pointer with
the embedded body snapshot, and consume the DRAFT it validated (conditional on
the draft's occ ``revision``) — there is never a moment with two active views
for one type, and a draft save landing mid-publish rejects the whole
transaction (ENTITYVIEW-003).

The draft body passes structural validation AND the semantic publish gate
 before anything transacts — so a draft that was legal when saved but
references a field a schema republish removed is refused here, not shipped. Emits ``EntityViewPublished``
(identifiers only); when a prior ACTIVE existed the event carries
``superseded_version`` + ``superseded_author`` (the prior VERSION row's
``created_by``) unless the partition is SYSTEM.

Publish takes no definition body, so which partition it addresses is the
``?scope=`` selector's answer (``definition_gate``); absent or
``tenant`` is the caller's own partition, unchanged, and ``platform`` is the
SYSTEM partition behind the service-write-only fence.
"""

import rbac
from domain.errors import ViewDefinitionValidationError, ViewNotFoundError
from domain.events import make_view_lifecycle_event
from domain.view_definitions import (
    build_active_row,
    build_version_row,
    detect_superseded_version,
    next_version_number,
    scope_for_partition,
    validate_definition,
)
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import writable_partition_for_request
from routes.semantic_gate import enforce_publish_gate

from models import ViewLifecycleResponse
from shared_utilities import json_response, publish_event, utc_iso

_repository = ViewsRepository()


@app.post("/entity-views/<entity_type_id>/publish")
@tracer.capture_method
def publish_view(entity_type_id: str):
    """Validate the draft, transact the publish, emit the event. Returns 200.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when no draft exists.
        ViewDefinitionValidationError: 400 (ENTITYVIEW-001) on a structurally
            invalid draft body.
        DraftRevisionConflictError: 409 (ENTITYVIEW-003) when the draft
            changed mid-publish.
        PublishVersionConflictError: 409 (ENTITYVIEW-008) when the version
            race is lost twice.
    """
    ctx = rbac.require_permission(rbac.PERM_PUBLISH)
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)
    actor = ctx.user_id or ctx.principal_id

    draft = _repository.get_draft(partition_tenant_id, entity_type_id)
    if draft is None:
        raise ViewNotFoundError(f"No draft exists for entity type '{entity_type_id}'")

    definition = draft.get("definition") or {}
    errors = validate_definition(definition)
    if errors:
        raise ViewDefinitionValidationError(
            "Draft failed structural validation; publish refused",
            errors=[e.to_dict() for e in errors],
        )
    # The PUBLISH GATE: every save-time semantic rule plus the
    # publish-only ones a draft is allowed to violate mid-composition — the
    # visible-section budget, "at least one visible content section", and a title
    # binding that actually resolves. Runs on the STORED body, so a draft written
    # before a schema changed is re-checked here rather than shipped stale.
    enforce_publish_gate(definition, partition_tenant_id, entity_type_id)

    # Read the prior ACTIVE for supersede detection BEFORE the swap replaces it.
    prior_active = _repository.get_active(partition_tenant_id, entity_type_id)
    # Rows without a numeric version (hand-seeded/installer) are skipped —
    # a bare int() over them would 500 the publish.
    version = next_version_number(
        [
            int(row["version"])
            for row in _repository.list_versions(partition_tenant_id, entity_type_id)
            if isinstance(row.get("version"), int)
        ]
    )

    scope = scope_for_partition(partition_tenant_id)
    now = utc_iso()
    published_version = _repository.publish_transaction(
        partition_tenant_id,
        entity_type_id,
        version_row=build_version_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=definition,
            version=version,
            actor=actor,
            now=now,
            draft_row=draft,
        ),
        active_row=build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=definition,
            version=version,
            published_by=actor,
            published_at=now,
        ),
        expected_draft_revision=int(draft["revision"]),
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
            "published",
            tenant_id=partition_tenant_id,
            entity_type_id=entity_type_id,
            scope=scope,
            version=published_version,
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
        ViewLifecycleResponse(entity_type_id=entity_type_id, scope=scope, version=published_version)
    )
