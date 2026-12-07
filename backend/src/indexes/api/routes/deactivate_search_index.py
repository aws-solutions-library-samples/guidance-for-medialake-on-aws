"""POST /indexes/search-indexes/<index_id>/deactivate — Deactivate an active index."""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import SearchIndexDeactivated
from handler import app, tracer
from infra.repositories import SearchIndexRepository

from models import SearchIndexResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
_repository = SearchIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.post("/indexes/search-indexes/<index_id>/deactivate")
@tracer.capture_method
def deactivate_search_index(index_id: str):
    """Deactivate an active search index.

    Only indexes with status ``active`` can be deactivated. Returns 400
    for any other source status.
    """
    ctx = get_current_context()

    record = _repository.get_index(ctx.tenant_id, index_id)
    if not record:
        raise NotFoundError(f"Search index '{index_id}' not found")

    if record.status != "active":
        raise BadRequestError(
            f"Cannot deactivate index in '{record.status}' status. "
            "Only 'active' indexes can be deactivated."
        )

    updated = _repository.update_status(
        tenant_id=ctx.tenant_id,
        index_id=index_id,
        new_status="deactivated",
        expected_version=record.version,
        updated_by=ctx.user_id,
    )

    publish_event(
        SearchIndexDeactivated(
            tenant_id=ctx.tenant_id,
            index_id=index_id,
        )
    )

    return json_response(
        data=SearchIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )
