"""The read plane's writes: relationship documents in the tenant's ``entities`` index.

Every edge is one ``relationship`` document written through ``entities_{t}_write``,
whatever its source kind; an asset-sourced link is a ``source_type: asset`` edge. Every
call goes through ``content_indexes``: by-id writes are checked by
``assert_document_matches``, and every by-query call carries the ``tenant_id`` and
``document_kind`` filters, so nothing here can reach an entity document that shares the
index. Nothing reads another service's index: the asset snapshot comes from the assets API
(``assets_gateway``).

Document ids are ``{tenant_id}:{relationship_id}``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger()

FAMILY = Family.ENTITIES
KIND = DocumentKind.RELATIONSHIP

#: The ``source_type`` of an asset-sourced edge.
ASSET_SOURCE = "asset"


def _get_client():
    from opensearch_client import get_client

    return get_client()


def _doc_id(tenant_id: str, relationship_id: str) -> str:
    """The relationship document id: ``{tenant_id}:{relationship_id}``."""
    return f"{tenant_id}:{relationship_id}"


def _query(*terms: dict[str, Any]) -> dict[str, Any]:
    """A ``bool.filter`` of the given clauses; content_indexes adds tenant and kind."""
    return {"bool": {"filter": list(terms)}} if terms else {"match_all": {}}


# ---------------------------------------------------------------------------
# Document writes
# ---------------------------------------------------------------------------


def index_relationship(doc: dict[str, Any]) -> None:
    """Index (create or replace) one relationship document."""
    target = content_indexes.resolve_write_target(FAMILY, doc["tenant_id"], KIND)
    content_indexes.assert_document_matches(target, doc)
    doc_id = _doc_id(doc["tenant_id"], doc["relationship_id"])
    logger.debug("Indexing relationship document", extra={"doc_id": doc_id})
    _get_client().index(index=target.index, id=doc_id, body=doc)


def delete_relationship(tenant_id: str, relationship_id: str) -> None:
    """Delete one relationship document (idempotent)."""
    content_indexes.delete_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": _query({"term": {"relationship_id": relationship_id}})},
        conflicts="proceed",
        ignore=[404],
    )


def delete_stale_docs(tenant_id: str, *, before: str, exclude_ids: set[str]) -> int:
    """Delete a tenant's relationship documents the rebuild did not re-project.

    A document is stale when its system-of-record ``REL#`` row is gone: the rebuild never
    re-projected it, so its ``projected_at`` predates the rebuild start. Pages the
    relationships older than ``before`` and deletes each whose id is NOT in the rebuild's
    seen set. A document (re)projected by an event during the rebuild carries a fresh
    ``projected_at`` and is excluded by the range; ``exclude_ids`` covers the rebuild's own
    writes that are not searchable yet. Returns the number deleted.
    """
    client = _get_client()
    deleted = 0
    search_after: list[Any] | None = None
    while True:
        body: dict[str, Any] = {
            "query": _query({"range": {"projected_at": {"lt": before}}}),
            "size": 200,
            "_source": ["relationship_id"],
            "sort": [{"relationship_id": "asc"}],
        }
        if search_after:
            body["search_after"] = search_after
        response = content_indexes.search(
            client, FAMILY, KIND, tenant=tenant_id, body=body, lifecycle=False
        )
        hits = (response.get("hits") or {}).get("hits") or []
        if not hits:
            break
        stale = [
            rid
            for rid in ((h.get("_source") or {}).get("relationship_id") or "" for h in hits)
            if rid and rid not in exclude_ids
        ]
        for relationship_id in stale:
            delete_relationship(tenant_id, relationship_id)
            deleted += 1
        search_after = hits[-1].get("sort")
        if not search_after:
            break
    return deleted


# ---------------------------------------------------------------------------
# Display refresh / tombstone (update_by_query through content_indexes)
# ---------------------------------------------------------------------------


def _update_by_query(tenant_id: str, query: dict[str, Any], script: dict[str, Any]) -> None:
    """Run ``update_by_query`` (``conflicts="proceed"``) and surface skipped documents.

    Skips are silent drops unless surfaced; a later event or the rebuild converges them.
    """
    response = content_indexes.update_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": query, "script": script},
        conflicts="proceed",
    )
    conflicts = (response or {}).get("version_conflicts") or 0
    if conflicts:
        logger.warning(
            "update_by_query skipped documents on version conflicts",
            extra={"tenant_id": tenant_id, "version_conflicts": conflicts},
        )


def update_endpoint_display(
    tenant_id: str, endpoint_id: str, side: str, display: dict[str, Any]
) -> None:
    """Replace one side's ``*_display`` on every edge whose ``{side}_id`` is ``endpoint_id``."""
    _update_by_query(
        tenant_id,
        _query({"term": {f"{side}_id": endpoint_id}}),
        {
            "lang": "painless",
            "source": f"ctx._source.{side}_display = params.display",
            "params": {"display": display},
        },
    )


def tombstone_endpoint(tenant_id: str, endpoint_id: str, side: str, *, status: str) -> None:
    """Set ``{side}_display.tombstone`` and its ``status``, keeping the rest of the snapshot.

    ``status`` is ``trashed`` (the link reads "In trash") or ``gone`` (purging or purged).
    """
    _update_by_query(
        tenant_id,
        _query({"term": {f"{side}_id": endpoint_id}}),
        {
            "lang": "painless",
            "source": (
                f"if (ctx._source.{side}_display != null) "
                f"{{ ctx._source.{side}_display.tombstone = true; "
                f"ctx._source.{side}_display.status = params.status }}"
            ),
            "params": {"status": status},
        },
    )


def update_asset_source(
    tenant_id: str, asset_id: str, display: dict[str, Any], predicates: dict[str, Any]
) -> None:
    """Replace the asset snapshot on every edge the asset is the source of."""
    from domain.read_plane import source_search_text

    _update_by_query(
        tenant_id,
        _query(
            {"term": {"source_type": ASSET_SOURCE}},
            {"term": {"source_id": asset_id}},
        ),
        {
            "lang": "painless",
            "source": (
                "ctx._source.source_display = params.display; "
                "ctx._source.predicates = params.predicates; "
                "ctx._source.source_search_text = params.text"
            ),
            "params": {
                "display": display,
                "predicates": predicates,
                "text": source_search_text(display, predicates),
            },
        },
    )


# ---------------------------------------------------------------------------
# Reads (distinct-id paging for bounded re-projection)
# ---------------------------------------------------------------------------


def iter_distinct_ids(tenant_id: str, field: str, *terms: dict[str, Any]) -> Iterator[str]:
    """Yield distinct values of ``field`` over the tenant's relationship documents."""
    client = _get_client()
    after: dict[str, Any] | None = None
    while True:
        composite: dict[str, Any] = {
            "size": 200,
            "sources": [{"value": {"terms": {"field": field}}}],
        }
        if after:
            composite["after"] = after
        body = {"query": _query(*terms), "size": 0, "aggs": {"ids": {"composite": composite}}}
        response = content_indexes.search(
            client, FAMILY, KIND, tenant=tenant_id, body=body, lifecycle=False
        )
        agg = (response.get("aggregations") or {}).get("ids") or {}
        buckets = agg.get("buckets") or []
        for bucket in buckets:
            yield bucket["key"]["value"]
        after = agg.get("after_key")
        if not after or not buckets:
            break
