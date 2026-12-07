"""PATCH /entities/<entity_id> — update a canonical entity's editable attributes.

Applies a partial update to the authoritative DynamoDB item (only the fields
present in the request body) and emits an ``EntityUpdated`` event so the
GraphSyncWorker re-MERGEs the vertex, the ``index_entities`` worker re-indexes
the OpenSearch doc, and the EmbeddingWorker re-embeds when the text changed.
Returns 404 when the entity does not exist for the caller's tenant.

Core attributes only (``name``, ``aliases``, ``externalIds``, ``entityTypeId``).
``metadata`` is refused by the request model: every metadata write goes through
the governed ``PATCH /entities/{id}/metadata`` (``routes/versioned_metadata.py``),
which validates against the compiled schema, honours editability floors and
grants, and versions the result. Location edits in particular need that path —
see ``routes/location.py`` for the atomic address+coordinates write.
"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import entity_updated
from handler import app, tracer
from infra.repositories import EntityRepository
from routes._provenance import activity_context

from models import EntityDetailResponse, UpdateEntityRequest
from shared_utilities import get_current_context, json_response, parse_request_body

_repository = EntityRepository()


@app.patch("/entities/<entity_id>")
@tracer.capture_method
def update_entity(entity_id: str):
    """Apply a partial update and commit it with its ``EntityUpdated`` event.

    Raises:
        NotFoundError: 404 when no entity with this id exists for the tenant.
    """
    ctx = get_current_context()
    req = parse_request_body(app, UpdateEntityRequest)
    return json_response(EntityDetailResponse.from_item(apply_update(ctx, entity_id, req)))


def apply_update(ctx, entity_id: str, req: UpdateEntityRequest) -> dict:
    """The whole of ``PATCH /entities/{id}`` minus HTTP; shared with the batch API.

    Raises ``NotFoundError`` when the entity does not exist for the tenant.
    """
    # Only the fields the client actually sent (snake_case attribute names).
    updates = req.model_dump(by_alias=False, exclude_unset=True, exclude_none=True)
    expected_version = updates.pop("expected_version", None)

    if not updates:
        # No-op update — return the current item if it exists (idempotent).
        item = _repository.get(ctx.tenant_id, entity_id)
        if item is None:
            raise NotFoundError(f"Entity '{entity_id}' not found")
        return item

    updated = _repository.update(
        ctx.tenant_id,
        entity_id,
        updates,
        ctx=activity_context(ctx),
        expected_version=expected_version,
        event_for=lambda after: entity_updated(ctx.tenant_id, after, ctx.user_id),
    )
    if updated is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return updated
