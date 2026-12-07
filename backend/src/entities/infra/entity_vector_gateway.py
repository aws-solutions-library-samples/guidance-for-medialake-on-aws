"""OpenSearch k-NN adapter for semantic entity search.

Backs ``GET /entities/search/semantic`` against the ``entities-vectors`` index the
EmbeddingWorker maintains (one document per searchable entity, id
``{tenant_id}:{entity_id}``). Tenant isolation is a ``tenant_id`` term filter applied
INSIDE the k-NN clause, so the engine searches only the tenant's vectors and ``k``
means "k of this tenant's entities" rather than "k overall, then filtered".

The client comes from the opensearch-client Lambda layer attached to the API
function.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.graph_models import ScoredEntity
from neptune_client import TenantIsolationError

logger = Logger(child=True)

_INDEX = os.environ.get("ENTITY_VECTORS_INDEX", "entities-vectors-0001")

#: The vector field and width the index was created with (see
#: ``OpenSearch.ENTITY_VECTORS_TEMPLATE_BODY`` in infra). A query vector of another
#: width is rejected here, before OpenSearch answers it with a 400.
VECTOR_FIELD = "embedding"
EMBEDDING_DIMENSIONS = 1024

MIN_K = 1
MAX_K = 1000


def _get_client():
    from opensearch_client import get_client

    return get_client()


def build_knn_query(
    embedding: list[float], tenant_id: str, k: int, entity_type: str | None = None
) -> dict[str, Any]:
    """The tenant-filtered k-NN search body.

    The filter sits inside the ``knn`` clause (efficient filtering), so HNSW search
    is restricted to the tenant's documents instead of post-filtering a global top-k,
    which could return fewer than ``k`` hits or none for a small tenant.

    ``entity_type`` narrows the same filter to one type (``entity_type_id`` is a
    keyword field), so ``k`` means "k of this tenant's entities of that type". The
    tenant term is present in both shapes.
    """
    tenant_term: dict[str, Any] = {"term": {"tenant_id": tenant_id}}
    knn_filter: dict[str, Any] = (
        {"bool": {"filter": [tenant_term, {"term": {"entity_type_id": entity_type}}]}}
        if entity_type
        else tenant_term
    )
    return {
        "size": k,
        "_source": ["entity_id", "name", "entity_type_id"],
        "query": {
            "knn": {
                VECTOR_FIELD: {
                    "vector": list(embedding),
                    "k": k,
                    "filter": knn_filter,
                }
            }
        },
    }


class EntityVectorGateway:
    """Semantic entity search over the OpenSearch ``entities-vectors`` index."""

    def semantic_search(
        self,
        embedding: list[float],
        tenant_id: str,
        k: int = 10,
        entity_type: str | None = None,
    ) -> list[ScoredEntity]:
        """Return the tenant's ``k`` entities nearest to ``embedding``, best first.

        Args:
            embedding: Query vector, :data:`EMBEDDING_DIMENSIONS` wide.
            tenant_id: Tenant identifier for isolation. Required.
            k: Number of results (1-1000).
            entity_type: Optional entity type id restricting the search.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
            ValueError: If the vector width or ``k`` is out of bounds.
        """
        if not tenant_id:
            raise TenantIsolationError()
        if len(embedding) != EMBEDDING_DIMENSIONS:
            raise ValueError(
                f"Embedding must be exactly {EMBEDDING_DIMENSIONS} dimensions, got {len(embedding)}"
            )
        if not (MIN_K <= k <= MAX_K):
            raise ValueError(f"k must be between {MIN_K} and {MAX_K}, got {k}")

        response = _get_client().search(
            index=_INDEX, body=build_knn_query(embedding, tenant_id, k, entity_type)
        )
        return _parse_hits(response, tenant_id)


def _parse_hits(response: dict, tenant_id: str) -> list[ScoredEntity]:
    """Map OpenSearch hits to ScoredEntity, best first.

    Defence in depth: a hit whose id is not in the tenant's ``{tenant}:`` id space is
    dropped even though the query filter already excludes it.
    """
    prefix = f"{tenant_id}:"
    scored: list[ScoredEntity] = []
    for hit in (response or {}).get("hits", {}).get("hits", []):
        if not str(hit.get("_id", "")).startswith(prefix):
            logger.warning("Dropping cross-tenant vector hit", extra={"doc_id": hit.get("_id")})
            continue
        source = hit.get("_source") or {}
        scored.append(
            ScoredEntity(
                entity_id=source.get("entity_id") or str(hit["_id"])[len(prefix) :],
                name=source.get("name") or "",
                entity_type=source.get("entity_type_id") or "",
                score=float(hit.get("_score") or 0.0),
            )
        )
    scored.sort(key=lambda s: s.score, reverse=True)
    return scored
