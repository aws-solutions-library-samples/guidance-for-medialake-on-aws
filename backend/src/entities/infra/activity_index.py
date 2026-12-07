"""The entity Activity index: one OpenSearch document per Activity row.

DynamoDB is authoritative; this index is the read plane for
``GET /entities/{id}/activity`` and can be rebuilt from the ``ACT#`` rows. It holds
ids, never related-object names. Documents are written only by the Activity relay.

The index is ``entity-activity-*``, deliberately outside ``entities-*``: the search
service's FGAC category reads ``entities-*``, and Activity is readable only through
the Entity Service, which applies the per-kind permissions.
"""

from __future__ import annotations

import json
import os
from typing import Any, Final

from domain.activity import activity_view

__all__ = [
    "INDEX_NAME",
    "READ_INDEX",
    "WRITE_INDEX",
    "ActivityIndexError",
    "activity_document",
    "count_entity_documents",
    "delete_entity_documents",
    "doc_id",
    "index_documents",
    "search_activity",
]

INDEX_NAME: Final[str] = os.environ.get("ACTIVITY_INDEX_NAME", "entity-activity-0001")

#: Read and write aliases. When the stack defines them
#: (``ACTIVITY_INDEX_READ_ALIAS`` / ``ACTIVITY_INDEX_WRITE_ALIAS``) searches and counts go
#: through the read alias and indexing and purge through the write alias, so a new index
#: revision can be swapped in without a code change. Until then both fall back to the
#: concrete index, which is what the stack sets today.
READ_INDEX: Final[str] = os.environ.get("ACTIVITY_INDEX_READ_ALIAS") or INDEX_NAME
WRITE_INDEX: Final[str] = os.environ.get("ACTIVITY_INDEX_WRITE_ALIAS") or INDEX_NAME

#: Newest first. ``batchSequence`` orders rows of one batch; ``activityId`` makes the
#: tuple unique, which ``search_after`` paging requires.
SORT: Final[list[dict[str, Any]]] = [
    {"occurredAt": {"order": "desc"}},
    {"batchSequence": {"order": "desc", "missing": -1}},
    {"activityId": {"order": "desc"}},
]


class ActivityIndexError(RuntimeError):
    """The Activity index could not be written or read."""


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def doc_id(entity_id: str, activity_id: str) -> str:
    """``{entityId}:{activityId}`` — stable, so a re-delivered row overwrites itself."""
    return f"{entity_id}:{activity_id}"


def activity_document(row: dict[str, Any]) -> dict[str, Any]:
    """The indexed form of an Activity row: its API view plus the tenant and actor type."""
    view = activity_view(row)
    doc = {**view, "tenantId": str(row["tenant_id"]), "actorType": view["actor"]["type"]}
    if "related" in view:
        doc["relatedIds"] = sorted({r["id"] for r in view["related"]})
    return doc


def index_documents(rows: list[dict[str, Any]]) -> list[bool]:
    """Bulk-index rows; one success flag per row, in order."""
    if not rows:
        return []
    lines: list[str] = []
    for row in rows:
        lines.append(
            json.dumps(
                {
                    "index": {
                        "_index": WRITE_INDEX,
                        "_id": doc_id(row["entity_id"], row["activity_id"]),
                    }
                }
            )
        )
        lines.append(json.dumps(activity_document(row), default=str))
    try:
        response = _client().bulk(body="\n".join(lines) + "\n")
    except Exception as exc:  # noqa: BLE001 - every row is reported failed and retried
        raise ActivityIndexError(f"activity bulk index failed: {type(exc).__name__}") from exc
    items = response.get("items") or []
    results = []
    for position in range(len(rows)):
        item = (items[position] if position < len(items) else {}).get("index") or {}
        results.append(200 <= int(item.get("status") or 500) < 300)
    return results


def delete_entity_documents(tenant_id: str, entity_id: str) -> int:
    """Delete every Activity document of one entity (purge). Returns the count."""
    body = {
        "query": {
            "bool": {
                "filter": [{"term": {"tenantId": tenant_id}}, {"term": {"entityId": entity_id}}]
            }
        }
    }
    try:
        response = _client().delete_by_query(index=WRITE_INDEX, body=body, conflicts="proceed")
    except Exception as exc:  # noqa: BLE001
        raise ActivityIndexError(f"activity delete failed: {type(exc).__name__}") from exc
    return int(response.get("deleted") or 0)


def count_entity_documents(tenant_id: str, entity_id: str) -> int:
    """How many Activity documents an entity still has (the purge's removal check)."""
    body = {
        "query": {
            "bool": {
                "filter": [{"term": {"tenantId": tenant_id}}, {"term": {"entityId": entity_id}}]
            }
        }
    }
    try:
        response = _client().count(index=READ_INDEX, body=body)
    except Exception as exc:  # noqa: BLE001
        raise ActivityIndexError(f"activity count failed: {type(exc).__name__}") from exc
    return int(response.get("count") or 0)


def search_activity(
    tenant_id: str,
    entity_id: str,
    *,
    filters: list[dict[str, Any]],
    size: int,
    search_after: list[Any] | None,
) -> tuple[list[dict[str, Any]], list[Any] | None, dict[str, Any]]:
    """One page of an entity's Activity, newest first, plus group counts.

    ``filters`` are extra OpenSearch filter clauses: the caller's query filters and
    the permission filters, applied before paging and counting so neither pages nor
    counts include rows the caller may not see.

    Returns ``(documents, next_search_after, aggregations)``.
    """
    body: dict[str, Any] = {
        "size": size + 1,
        "track_total_hits": True,
        "query": {
            "bool": {
                "filter": [
                    {"term": {"tenantId": tenant_id}},
                    {"term": {"entityId": entity_id}},
                    *filters,
                ]
            }
        },
        "sort": SORT,
        "aggs": {
            "by_run": {"terms": {"field": "runId", "size": 100}},
            "by_batch": {"terms": {"field": "batchId", "size": 100}},
            "by_operation": {"terms": {"field": "operationId", "size": 200}},
            "by_kind": {"terms": {"field": "kind", "size": 50}},
        },
    }
    if search_after:
        body["search_after"] = search_after
    try:
        response = _client().search(index=READ_INDEX, body=body)
    except Exception as exc:  # noqa: BLE001
        raise ActivityIndexError(f"activity search failed: {type(exc).__name__}") from exc
    hits = response.get("hits", {}).get("hits", [])
    page = hits[:size]
    more = len(hits) > size and bool(page)
    aggs = response.get("aggregations") or {}
    aggs["total"] = int((response.get("hits", {}).get("total") or {}).get("value") or 0)
    return (
        [h.get("_source", {}) for h in page],
        list(page[-1].get("sort") or []) if more else None,
        aggs,
    )
