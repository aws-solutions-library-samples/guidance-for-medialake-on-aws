"""GET /entities/search/semantic — Semantic search via vector embeddings.

Embeds the query text with Amazon Bedrock Titan Text Embeddings V2
(``amazon.titan-embed-text-v2:0``, 1024 dimensions, normalized — the same request
the EmbeddingWorker makes, so query and document vectors share one space), then
runs a tenant-filtered k-NN search over the OpenSearch ``entities-vectors`` index.

Query parameters:
    q       (required) — query text to embed and search by.
    k       (optional, default 10) — maximum results to return, bounded 1-1000.
    entityType (optional) — restrict results to one entity type id
            (``^[a-z][a-z0-9-]{0,63}$``); the tenant filter still applies.

Response: paginated list of entities ranked by descending cosine similarity.
"""

from __future__ import annotations

import json
import re
from typing import Any

import boto3
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    InternalServerError,
)
from handler import app, logger, tracer
from infra.entity_vector_gateway import EMBEDDING_DIMENSIONS, EntityVectorGateway

from models import SemanticSearchHit
from shared_utilities import get_current_context, paginated_response

# ----------------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------------

_EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
_DEFAULT_K = 10
_MIN_K = 1
_MAX_K = 1000
#: Entity type ids are lowercase slugs; anything else is refused before it reaches
#: the OpenSearch term filter.
_ENTITY_TYPE_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")


# ----------------------------------------------------------------------------
# Lazy-initialized singletons
# ----------------------------------------------------------------------------

_bedrock_client: Any | None = None
_gateway: EntityVectorGateway | None = None


def _get_bedrock_client() -> Any:
    """Return a cached Bedrock Runtime client, creating it lazily."""
    global _bedrock_client
    if _bedrock_client is None:
        _bedrock_client = boto3.client("bedrock-runtime")
    return _bedrock_client


def _get_gateway() -> EntityVectorGateway:
    """Return a cached EntityVectorGateway, creating it lazily."""
    global _gateway
    if _gateway is None:
        _gateway = EntityVectorGateway()
    return _gateway


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------


def _parse_k(raw: str | None) -> int:
    """Parse and validate the ``k`` query parameter.

    Returns the default when missing. Raises BadRequestError when the value
    is non-integer or outside the inclusive bounds [_MIN_K, _MAX_K].
    """
    if raw is None or raw == "":
        return _DEFAULT_K
    try:
        k = int(raw)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("k must be an integer") from exc
    if k < _MIN_K or k > _MAX_K:
        raise BadRequestError(f"k must be between {_MIN_K} and {_MAX_K} (inclusive)")
    return k


def _parse_entity_type(raw: str | None) -> str | None:
    """Parse the optional ``entityType`` query parameter.

    Returns None when missing or empty. Raises BadRequestError when the value is
    not an entity type id slug.
    """
    if raw is None or raw == "":
        return None
    if not _ENTITY_TYPE_RE.fullmatch(raw):
        raise BadRequestError("entityType must match ^[a-z][a-z0-9-]{0,63}$")
    return raw


def _generate_query_embedding(query_text: str) -> list[float]:
    """Embed ``query_text`` with Titan V2 at the index width, normalized.

    Raises:
        InternalServerError: if Bedrock returns a malformed response.
    """
    client = _get_bedrock_client()
    response = client.invoke_model(
        modelId=_EMBEDDING_MODEL_ID,
        body=json.dumps(
            {"inputText": query_text, "dimensions": EMBEDDING_DIMENSIONS, "normalize": True}
        ),
        contentType="application/json",
        accept="application/json",
    )
    payload = json.loads(response["body"].read())
    embedding = payload.get("embedding")
    if not isinstance(embedding, list) or len(embedding) != EMBEDDING_DIMENSIONS:
        raise InternalServerError("Embedding model returned an invalid response")
    return embedding


# ----------------------------------------------------------------------------
# Route
# ----------------------------------------------------------------------------


@app.get("/entities/search/semantic")
@tracer.capture_method
def search_entities_semantic():
    """Semantic search entities by query text using k-NN vector search."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    query_text = (params.get("q") or "").strip()
    if not query_text:
        raise BadRequestError("Missing required query parameter: q")

    k = _parse_k(params.get("k"))
    entity_type = _parse_entity_type(params.get("entityType"))

    logger.info(
        "Semantic search invoked",
        extra={
            "tenant_id": ctx.tenant_id,
            "k": k,
            "entity_type": entity_type,
            "query_length": len(query_text),
        },
    )

    embedding = _generate_query_embedding(query_text)

    results = _get_gateway().semantic_search(
        embedding=embedding,
        tenant_id=ctx.tenant_id,
        k=k,
        entity_type=entity_type,
    )

    items = [
        SemanticSearchHit.from_domain(scored).model_dump(mode="json", by_alias=True)
        for scored in results
    ]

    return paginated_response(
        items=items,
        next_cursor=None,
        has_more=False,
        page_size=k,
        convert_case=False,
    )
