"""PUT /entity-views/<entity_type_id>/draft — optimistic-concurrency draft save.

The body is an envelope ``{revision, definition}``: ``revision`` is the occ
token the caller read (wire naming — ``version`` is the lifecycle number).
A conflicting save is rejected with ENTITYVIEW-003 and a refresh path (the
current revision rides in ``details``) — conflicting drafts are never merged.
"""

import rbac
from domain.errors import ViewNotFoundError
from domain.view_definitions import (
    build_draft_row,
    next_revision,
    partition_tenant_for_scope,
)
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import validate_and_gate

from models import UpdateDraftRequest, ViewDraftDetailResponse
from shared_utilities import json_response, parse_request_body, utc_iso

_repository = ViewsRepository()


@app.put("/entity-views/<entity_type_id>/draft")
@tracer.capture_method
def update_draft(entity_type_id: str):
    """Validate, gate, and conditionally save the draft at the caller's revision.

    Raises:
        ViewNotFoundError: 404 (ENTITYVIEW-006) when no draft exists.
        DraftRevisionConflictError: 409 (ENTITYVIEW-003) on a stale revision.
    """
    ctx = rbac.require_permission(rbac.PERM_UPDATE)
    req = parse_request_body(app, UpdateDraftRequest)

    _, scope = validate_and_gate(req.definition, ctx.tenant_id, path_entity_type_id=entity_type_id)
    partition_tenant_id = partition_tenant_for_scope(scope, ctx.tenant_id)

    # Read the existing draft for creation provenance (created_by/at survive
    # saves). Correctness does NOT ride this read — the conditional write
    # below still guards the race.
    existing = _repository.get_draft(partition_tenant_id, entity_type_id)
    if existing is None:
        raise ViewNotFoundError(f"No draft exists for entity type '{entity_type_id}'")

    row = build_draft_row(
        entity_type_id=entity_type_id,
        scope=scope,
        definition=req.definition,
        revision=next_revision(req.revision),
        actor=ctx.user_id,
        now=utc_iso(),
        created_by=existing.get("created_by"),
        created_at=existing.get("created_at"),
        # HOW the draft came to exist survives every save. `build_draft_row`
        # writes the whole row, so an omitted provenance is an ERASED one: the first
        # editor save of a wizard-created draft would relabel it `blank` and the Source
        # column would report tenant-authored for a draft the wizard composed.
        generation_provenance=_text(existing.get("generation_provenance")),
        # And so does the AI run's account. Same erasure hazard, one step
        # worse: `generation_provenance` degrades to `blank`, which is merely wrong, but a
        # dropped `generation_record` deletes the only record that the draft the author is
        # editing was repaired once and still carries N residual findings — the thing story
        # 6.2's review surface exists to show them.
        generation_record=_mapping(existing.get("generation_record")),
        # And the RECIPE. Same erasure hazard again, and the consequence is the one
        # the rebuild route exists to avoid: without the answers a rebuild has nothing to
        # re-run, so an editor save would silently take "rebuild from the current schema" away
        # from the author.
        generation_answers=_mapping(existing.get("generation_answers")),
    )
    _repository.put_draft(partition_tenant_id, entity_type_id, row, expected_revision=req.revision)

    return json_response(ViewDraftDetailResponse.from_row(row))


def _text(value: object) -> str | None:
    """A stored string attribute, or ``None`` — never a non-string coerced into one."""
    return value if isinstance(value, str) and value else None


def _mapping(value: object) -> dict | None:
    """A stored map attribute, or ``None`` — an empty map is dropped, not stored.

    ``{}`` would be a generation record that says nothing, which reads as "there was a
    run and it recorded no outcome". Absent is the honest spelling of "no run".
    """
    return value if isinstance(value, dict) and value else None
