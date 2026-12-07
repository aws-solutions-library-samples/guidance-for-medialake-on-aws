"""DELETE /indexes/search-indexes/<index_id> — Request deletion of a search index."""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import SearchIndexDeleteRequested
from handler import app, tracer
from infra.repositories import SearchIndexRepository

from models import SearchIndexResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError, NotFoundError

logger = Logger(child=True)
_repository = SearchIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

_DELETABLE_STATUSES = {"active", "deactivated"}


@app.delete("/indexes/search-indexes/<index_id>")
@tracer.capture_method
def delete_search_index(index_id: str):
    """Request async deletion of a search index.

    System indexes cannot be deleted (403). Only indexes in ``active`` or
    ``deactivated`` status may be deleted (400 otherwise). Transitions the
    record to ``deleting`` and publishes a ``SearchIndexDeleteRequested``
    event for the delete worker.
    """
    ctx = get_current_context()

    record = _repository.get_index(ctx.tenant_id, index_id)
    if not record:
        raise NotFoundError(f"Search index '{index_id}' not found")

    if record.is_system:
        raise ForbiddenError("System indexes cannot be deleted")

    if record.status not in _DELETABLE_STATUSES:
        raise BadRequestError(
            f"Cannot delete index in '{record.status}' status. "
            "Only 'active' or 'deactivated' indexes can be deleted."
        )

    updated = _repository.update_status(
        tenant_id=ctx.tenant_id,
        index_id=index_id,
        new_status="deleting",
        expected_version=record.version,
        updated_by=ctx.user_id,
    )

    publish_event(
        SearchIndexDeleteRequested(
            tenant_id=ctx.tenant_id,
            index_id=index_id,
        )
    )

    return json_response(
        data=SearchIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True),
        status_code=202,
    )
