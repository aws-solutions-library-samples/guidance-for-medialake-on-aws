"""POST /indexes/search-indexes/<index_id>/activate — Reactivate a deactivated index."""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import SearchIndexActivated
from handler import app, tracer
from infra.repositories import SearchIndexRepository

from models import SearchIndexResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
_repository = SearchIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.post("/indexes/search-indexes/<index_id>/activate")
@tracer.capture_method
def activate_search_index(index_id: str):
    """Activate a deactivated search index.

    Only indexes with status ``deactivated`` can be activated. Returns 400
    for any other source status.
    """
    ctx = get_current_context()

    record = _repository.get_index(ctx.tenant_id, index_id)
    if not record:
        raise NotFoundError(f"Search index '{index_id}' not found")

    if record.status != "deactivated":
        raise BadRequestError(
            f"Cannot activate index in '{record.status}' status. "
            "Only 'deactivated' indexes can be activated."
        )

    updated = _repository.update_status(
        tenant_id=ctx.tenant_id,
        index_id=index_id,
        new_status="active",
        expected_version=record.version,
        updated_by=ctx.user_id,
    )

    publish_event(
        SearchIndexActivated(
            tenant_id=ctx.tenant_id,
            index_id=index_id,
        )
    )

    return json_response(
        data=SearchIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )
