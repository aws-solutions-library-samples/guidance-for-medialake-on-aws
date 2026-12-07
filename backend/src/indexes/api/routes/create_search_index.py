"""POST /indexes/search-indexes — Create a new search index."""

import os

from aws_lambda_powertools import Logger
from domain.events import SearchIndexCreateRequested
from domain.validation import validate_physical_name_no_sys
from handler import app, tracer
from infra.repositories import SearchIndexRepository

from models import CreateSearchIndexRequest, SearchIndexResponse
from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.events import publish_event

logger = Logger(child=True)
_repository = SearchIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.post("/indexes/search-indexes")
@tracer.capture_method
def create_search_index():
    """Create a new search index with status ``pending``.

    Validates the request body, generates a ``sidx-{uuid}`` ID, persists
    the record in DynamoDB, and publishes a ``SearchIndexCreateRequested``
    event so the create worker can provision the physical index.
    """
    body = parse_request_body(app, CreateSearchIndexRequest)
    ctx = get_current_context()

    index_id = f"sidx-{new_id()}"

    # Reject names that would collide with the system namespace
    candidate_name = f"{ctx.tenant_id}-{body.indexType}-{index_id[:18]}"
    validate_physical_name_no_sys(candidate_name)

    record = _repository.create_index(
        tenant_id=ctx.tenant_id,
        index_id=index_id,
        body=body,
        created_by=ctx.user_id,
    )

    publish_event(
        SearchIndexCreateRequested(
            tenant_id=ctx.tenant_id,
            index_id=index_id,
            index_type=body.indexType,
            storage_backend=body.storageBackend,
        )
    )

    return json_response(
        data=SearchIndexResponse.from_domain(record).model_dump(mode="json", by_alias=True),
        status_code=202,
    )
