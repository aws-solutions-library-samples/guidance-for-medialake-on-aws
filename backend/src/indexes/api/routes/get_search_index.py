"""GET /indexes/search-indexes/<index_id> — Retrieve a single search index."""

import os

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.content_index_listing import get_content_index
from infra.repositories import SearchIndexRepository

from models import SearchIndexResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
_TABLE = os.environ.get("CONFIG_TABLE_NAME", "")
_repository = SearchIndexRepository(_TABLE)


@app.get("/indexes/search-indexes/<index_id>")
@tracer.capture_method
def get_search_index(index_id: str):
    """Get a search index by ID: a registry record, or one of the caller's content indexes."""
    ctx = get_current_context()

    record = _repository.get_index(ctx.tenant_id, index_id) or get_content_index(
        _TABLE, ctx.tenant_id, index_id
    )
    if not record:
        raise NotFoundError(f"Search index '{index_id}' not found")

    return json_response(
        data=SearchIndexResponse.from_domain(record).model_dump(mode="json", by_alias=True)
    )
