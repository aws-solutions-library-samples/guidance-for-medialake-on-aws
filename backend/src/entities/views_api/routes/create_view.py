"""POST /entity-views — create a View Definition draft.

The request body IS the definition document (the ``contracts/`` schema is the
request contract — ``entityTypeId`` and ``scope`` ride inside it). Every write
passes the structural gate (validation → path/scope checks → unknown-type
check), then lands as the at-most-one DRAFT row via a conditional create —
create-over-existing-draft is a typed 409 naming the draft's author
(ENTITYVIEW-004), never a silent overwrite.

## The one exception, and why it is not an overwrite

A create from a SERVICE principal whose document is IDENTICAL to the existing draft
returns 200 with that draft instead of 409. That is the interrupted-import replay:
the Templates engine created the draft, the job died before its activate step, and
the retry sends the same document. It is not an overwrite because nothing is
written — the row is already exactly what the caller asked for. A HUMAN still gets
the 409 naming the author, because that error is a collaboration signal and a
person has that conversation to have.

This exists because the alternative is dangerous. The engine used to classify the
409 as ``already_created`` and proceed to activate, which publishes **whatever
draft is there** — including a tenant's own unfinished work, filed under the
release's lineage as though the template had shipped it. There is no field that
distinguishes an import-created draft from a hand-authored one (draft rows carry
no ``generation_provenance``), so identity of CONTENT is the discriminator that
exists: same document → the replay is safe; different document → 409, the import
fails cleanly, and the tenant's draft is untouched.
"""

import rbac
from domain.errors import DraftAlreadyExistsError
from domain.view_definitions import (
    INITIAL_REVISION,
    build_draft_row,
    partition_tenant_for_scope,
)
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import validate_and_gate

from models import ViewDraftDetailResponse
from shared_utilities import json_response, utc_iso

_repository = ViewsRepository()


@app.post("/entity-views")
@tracer.capture_method
def create_view():
    """Validate structurally, gate the write, and create the draft. Returns 201.

    Returns 200 (not 201) for a replayed create whose document is identical to the
    existing draft — see the module docstring.
    """
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    definition = app.current_event.json_body or {}

    entity_type_id, scope = validate_and_gate(definition, ctx.tenant_id)
    partition_tenant_id = partition_tenant_for_scope(scope, ctx.tenant_id)

    row = build_draft_row(
        entity_type_id=entity_type_id,
        scope=scope,
        definition=definition,
        revision=INITIAL_REVISION,
        actor=ctx.user_id,
        now=utc_iso(),
    )
    try:
        _repository.put_draft(
            partition_tenant_id,
            entity_type_id,
            row,
            expected_revision=None,
        )
    except DraftAlreadyExistsError:
        # Only a SERVICE principal replays, and only an identical document is a replay.
        #
        # Narrowed to services deliberately: a HUMAN who posts a body that happens to
        # match gets the 409 naming the draft's author, which is the collaboration signal
        # that error exists for ("bob, alice is already drafting this"). The import engine
        # has no such conversation to have — it is retrying its own step.
        if getattr(ctx, "principal_type", "user") != "service":
            raise
        existing = _repository.get_draft(partition_tenant_id, entity_type_id)
        # Identity of CONTENT, not of author: the author of an import-created draft is
        # the human who started the import, so it cannot tell the two cases apart. The
        # document can, and it is the thing that matters — a replay asks for a state that
        # already holds, and anything else is a different document that must not be
        # published under this release's lineage.
        if not _is_same_document(existing, definition):
            raise
        return json_response(ViewDraftDetailResponse.from_row(existing))

    return json_response(ViewDraftDetailResponse.from_row(row), status_code=201)


def _is_same_document(existing_row: dict | None, definition: dict) -> bool:
    """Whether an existing draft already holds exactly this document.

    Compared as parsed documents, which is what ``get_draft`` returns: the repository
    already converts DynamoDB's ``Decimal`` back to native numbers on read, so this is a
    like-for-like comparison rather than a byte one — a byte comparison would report a
    difference for a document that round-tripped unchanged.
    """
    if not isinstance(existing_row, dict):
        return False
    return existing_row.get("definition") == definition
