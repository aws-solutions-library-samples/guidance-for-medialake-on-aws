"""PUT /indexes/search-indexes/<index_id> — Update search index metadata."""

import os

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.repositories import SearchIndexRepository

from models import SearchIndexResponse, UpdateSearchIndexRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)
_repository = SearchIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.put("/indexes/search-indexes/<index_id>")
@tracer.capture_method
def update_search_index(index_id: str):
    """Update search index name/description with optimistic concurrency.

    The request must include a ``version`` field matching the current record.
    Returns 409 on version mismatch, 404 if the index does not exist.
    """
    body = parse_request_body(app, UpdateSearchIndexRequest)
    ctx = get_current_context()

    updates: dict = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.description is not None:
        updates["description"] = body.description

    updated = _repository.update_index(
        tenant_id=ctx.tenant_id,
        index_id=index_id,
        updates=updates,
        expected_version=body.version,
        updated_by=ctx.user_id,
    )

    return json_response(
        data=SearchIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )
