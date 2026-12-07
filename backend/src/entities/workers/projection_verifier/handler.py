"""Projection verifier: is anything of a purging entity still projected?

The purge saga runs outside the VPC and cannot read OpenSearch or Neptune, so before it
deletes ``CORE`` it asks this function (inside the VPC, on the relay's role) whether any
projection of the entity remains. Read-only: it never deletes. The saga re-publishes the
removal events and retries through the job checkpoint when anything is pending.

Sinks checked, each by entity id:

``search``
    the entity search document (``{tenant}:{entity}``), via the read alias.
``vector``
    the embedding document in the entity vectors index.
``activity``
    every Activity document of the entity.
``graph``
    the ``Entity`` vertex in Neptune.

An unreachable sink is an error, not "absent": the answer is only useful if it is true,
so the invocation fails and the saga step is retried.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware, content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SINK_SEARCH = "search"
SINK_VECTOR = "vector"
SINK_ACTIVITY = "activity"
SINK_GRAPH = "graph"

VECTORS_INDEX = os.environ.get("ENTITY_VECTORS_INDEX", "entities-vectors-0001")


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def _count_by_id(index: str, doc_id: str) -> int:
    response = _client().count(index=index, body={"query": {"ids": {"values": [doc_id]}}})
    return int(response.get("count") or 0)


def search_documents(tenant_id: str, entity_id: str) -> int:
    """Entity documents (kind ``entity``) the tenant's entities index still holds for it."""
    return content_indexes.count(
        _client(),
        Family.ENTITIES,
        DocumentKind.ENTITY,
        tenant=tenant_id,
        query={"term": {"entity_id": entity_id}},
        lifecycle=False,
    )


def vector_documents(tenant_id: str, entity_id: str) -> int:
    return _count_by_id(VECTORS_INDEX, f"{tenant_id}:{entity_id}")


def activity_documents(tenant_id: str, entity_id: str) -> int:
    from infra import activity_index

    return activity_index.count_entity_documents(tenant_id, entity_id)


def graph_vertices(tenant_id: str, entity_id: str) -> int:
    from neptune_client import NeptuneClient
    from neptune_client.queries import _escape

    query = (
        f"MATCH (v {{id: {_escape(entity_id)}, tenantId: {_escape(tenant_id)}}}) "
        "RETURN count(v) AS n"
    )

    async def run() -> dict:
        client = NeptuneClient.from_env()
        try:
            return await client.execute_query(query, tenant_id=tenant_id)
        finally:
            await client.close()

    rows = (asyncio.run(run()) or {}).get("results") or []
    return int((rows[0] or {}).get("n") or 0) if rows else 0


#: Sink name → counter. A module-level table so tests (and a deployment that lacks a
#: sink) swap one entry rather than the whole function.
CHECKS: dict[str, Callable[[str, str], int]] = {
    SINK_SEARCH: search_documents,
    SINK_VECTOR: vector_documents,
    SINK_ACTIVITY: activity_documents,
    SINK_GRAPH: graph_vertices,
}


def pending_sinks(tenant_id: str, entity_id: str) -> list[str]:
    """The sinks that still hold something for this entity, sorted. Raises if one cannot answer."""
    return sorted(sink for sink, count in CHECKS.items() if count(tenant_id, entity_id) > 0)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    tenant_id = str(event.get("tenantId") or "")
    entity_id = str(event.get("entityId") or "")
    if not (tenant_id and entity_id):
        raise ValueError("projection verification requires tenantId and entityId")
    pending = pending_sinks(tenant_id, entity_id)
    logger.info("projection verification", extra={"entity_id": entity_id, "pending": pending})
    return {"entityId": entity_id, "pending": pending}
