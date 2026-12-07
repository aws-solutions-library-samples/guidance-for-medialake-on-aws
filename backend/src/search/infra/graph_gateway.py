"""OpenSearch reads behind ``POST /search/graph``.

Six bounded queries, all against the tenant's content indexes through
``content_indexes`` (which adds the ``tenant_id`` and ``document_kind`` filters):

* entity resolution, the similar-name check and id lookup on kind ``entity`` of
  ``entities_{t}_read``;
* one hop on kind ``relationship`` of the same index (written by the entity service's
  read-plane projector; asset-sourced edges excluded);
* assets on kind ``asset`` of ``assets_{t}_read`` through ``entity_ids``;
* segments on kind ``segment`` of ``segments_{t}_read`` through
  ``segment_entity_evidence``.

User-facing reads apply the lifecycle clauses (Trash, purging, superseded versions,
merged entities). A missing index or a failed query raises :class:`GraphReadUnavailable`:
an empty answer would read as "these people never met".
"""

from __future__ import annotations

from typing import Any

from infra.search_gateway import _client

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

#: Segments returned per request are capped by the plan; this bounds a single read.
_MAX_TERMS = 1000


class GraphReadUnavailable(RuntimeError):
    """A graph read failed. Distinct from an empty result."""


#: The asset-sourced edges, which a one-hop entity traversal never follows.
_ASSET_EDGE: dict[str, Any] = {"term": {"source_type": "asset"}}


def _search(
    tenant_id: str,
    family: Family,
    kind: DocumentKind,
    body: dict[str, Any],
    *,
    lifecycle: bool,
) -> dict[str, Any]:
    try:
        response = content_indexes.search(
            _client(), family, kind, tenant=tenant_id, body=body, lifecycle=lifecycle
        )
    except Exception as exc:
        raise GraphReadUnavailable(f"{family}/{kind}: {exc}") from exc
    if response.get("timed_out") or int((response.get("_shards") or {}).get("failed", 0)):
        raise GraphReadUnavailable(f"{family}/{kind}: partial result")
    return response


def _hits(response: dict[str, Any]) -> list[dict[str, Any]]:
    return ((response.get("hits") or {}).get("hits")) or []


def _total(response: dict[str, Any]) -> int:
    total = (response.get("hits") or {}).get("total")
    if isinstance(total, dict):
        return int(total.get("value", 0))
    return int(total or 0)


def _entity_query() -> dict[str, Any]:
    """A ``bool`` to fill; tenant, kind and lifecycle come from ``content_indexes``."""
    return {"filter": []}


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if v]
    return [str(value)] if value else []


def _set_query(
    field: str,
    sets: list[list[str]],
    require_all: bool,
    any_of: list[list[str]] | None,
) -> dict[str, Any]:
    """Every set in ``sets`` (or any, without ``require_all``), and one of ``any_of``."""
    clauses = [{"terms": {field: values[:_MAX_TERMS]}} for values in sets]
    query: dict[str, Any] = {"filter": list(clauses if require_all else [])}
    either = clauses if not require_all else []
    if any_of:
        either = [{"terms": {field: values[:_MAX_TERMS]}} for values in any_of]
    if either:
        query["should"] = either
        query["minimum_should_match"] = 1
    return query


class OpenSearchGraphGateway:
    """The :class:`domain.graph_executor.GraphGateway` over the search read planes."""

    def find_entities(
        self, tenant_id: str, name: str, entity_type: str | None, limit: int
    ) -> list[dict[str, Any]]:
        query = _entity_query()
        if entity_type:
            query["filter"].append({"term": {"entity_type_id": entity_type}})
        query["should"] = [
            {"term": {"name.keyword": {"value": name, "boost": 10}}},
            {"term": {"aliases.keyword": {"value": name, "boost": 8}}},
            {"match_phrase": {"name": {"query": name, "boost": 5}}},
            {"match_phrase": {"aliases": {"query": name, "boost": 4}}},
            {"match": {"name": {"query": name, "operator": "and", "fuzziness": "AUTO"}}},
        ]
        query["minimum_should_match"] = 1
        response = _search(
            tenant_id,
            Family.ENTITIES,
            DocumentKind.ENTITY,
            {
                "size": limit,
                "_source": ["entity_id", "name", "aliases", "entity_type_id"],
                "query": {"bool": query},
            },
            lifecycle=True,
        )
        return [
            {
                "entityId": src.get("entity_id") or hit.get("_id"),
                "name": src.get("name") or "",
                "aliases": _as_list(src.get("aliases")),
                "entityTypeId": src.get("entity_type_id") or "",
                "score": hit.get("_score"),
            }
            for hit in _hits(response)
            if (src := hit.get("_source") or {}) is not None
        ]

    def find_similar(
        self, tenant_id: str, name: str, entity_type: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """Entities sharing any word of ``name``, fuzzily, for the executor to filter."""
        query = _entity_query()
        if entity_type:
            query["filter"].append({"term": {"entity_type_id": entity_type}})
        query["should"] = [
            {"match": {"name": {"query": name, "operator": "or", "fuzziness": "AUTO"}}},
            {"match": {"aliases": {"query": name, "operator": "or", "fuzziness": "AUTO"}}},
        ]
        query["minimum_should_match"] = 1
        response = _search(
            tenant_id,
            Family.ENTITIES,
            DocumentKind.ENTITY,
            {
                "size": limit,
                "_source": ["entity_id", "name", "aliases", "entity_type_id"],
                "query": {"bool": query},
            },
            lifecycle=True,
        )
        return [
            {
                "entityId": src.get("entity_id") or hit.get("_id"),
                "name": src.get("name") or "",
                "aliases": _as_list(src.get("aliases")),
                "entityTypeId": src.get("entity_type_id") or "",
            }
            for hit in _hits(response)
            if (src := hit.get("_source") or {}) is not None
        ]

    def get_entities(self, tenant_id: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        # By id, so no lifecycle: an edge may name a trashed entity, and it still has a name.
        response = _search(
            tenant_id,
            Family.ENTITIES,
            DocumentKind.ENTITY,
            {
                "size": min(len(ids), _MAX_TERMS),
                "_source": ["entity_id", "name", "entity_type_id"],
                "query": {"bool": {"filter": [{"terms": {"entity_id": ids[:_MAX_TERMS]}}]}},
            },
            lifecycle=False,
        )
        out: dict[str, dict[str, Any]] = {}
        for hit in _hits(response):
            src = hit.get("_source") or {}
            eid = src.get("entity_id") or hit.get("_id")
            if eid:
                out[eid] = {
                    "name": src.get("name") or "",
                    "entityTypeId": src.get("entity_type_id") or "",
                }
        return out

    def related_entities(
        self,
        tenant_id: str,
        ids: list[str],
        relationships: tuple[str, ...],
        direction: str,
        to_type: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        if not ids:
            return []
        sides = []
        if direction in ("out", "any"):
            sides.append(("source_id", "target_id", "target_type"))
        if direction in ("in", "any"):
            sides.append(("target_id", "source_id", "source_type"))
        should = []
        for from_field, _, other_type_field in sides:
            clause: list[dict[str, Any]] = [{"terms": {from_field: ids[:_MAX_TERMS]}}]
            if to_type:
                clause.append({"term": {other_type_field: to_type}})
            should.append({"bool": {"filter": clause}})
        filters: list[dict[str, Any]] = []
        if relationships:
            filters.append({"terms": {"relationship_type": list(relationships)}})
        response = _search(
            tenant_id,
            Family.ENTITIES,
            DocumentKind.RELATIONSHIP,
            {
                "size": limit,
                "_source": [
                    "relationship_type",
                    "source_id",
                    "source_type",
                    "target_id",
                    "target_type",
                ],
                "query": {
                    "bool": {
                        "filter": filters,
                        "must_not": [_ASSET_EDGE],
                        "should": should,
                        "minimum_should_match": 1,
                    }
                },
                "sort": [{"created_at": "asc"}],
            },
            # Relationship documents carry no lifecycle fields.
            lifecycle=False,
        )
        wanted = set(ids)
        edges = []
        for hit in _hits(response):
            src = hit.get("_source") or {}
            for from_field, other_field, other_type_field in sides:
                if src.get(from_field) in wanted and (
                    not to_type or src.get(other_type_field) == to_type
                ):
                    edges.append(
                        {
                            "fromId": src.get(from_field),
                            "otherId": src.get(other_field),
                            "otherType": src.get(other_type_field),
                            "relationshipType": src.get("relationship_type"),
                        }
                    )
                    break
        return edges

    def assets_with(
        self,
        tenant_id: str,
        sets: list[list[str]],
        require_all: bool,
        limit: int,
        any_of: list[list[str]] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        query = _set_query("entity_ids", sets, require_all, any_of)
        response = _search(
            tenant_id,
            Family.ASSETS,
            DocumentKind.ASSET,
            {
                "size": limit,
                "track_total_hits": True,
                "_source": [
                    "asset_id",
                    "title",
                    "asset_type",
                    "thumbnail_path",
                    "entity_ids",
                    "entity_ids_direct",
                ],
                "query": {"bool": query},
                "sort": [{"title.keyword": "asc"}, {"asset_id": "asc"}],
            },
            lifecycle=True,
        )
        return [hit.get("_source") or {} for hit in _hits(response)], _total(response)

    def segments_with(
        self,
        tenant_id: str,
        sets: list[list[str]],
        require_all: bool,
        limit: int,
        any_of: list[list[str]] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        query = _set_query("segment_entity_evidence", sets, require_all, any_of)
        response = _search(
            tenant_id,
            Family.ASSETS,
            DocumentKind.SEGMENT,
            {
                "size": limit,
                "track_total_hits": True,
                "_source": [
                    "asset_id",
                    "asset_title",
                    "segment_id",
                    "namespace",
                    "start_ms",
                    "end_ms",
                    "label",
                    "segment_entity_ids",
                    "segment_entity_evidence_detail",
                ],
                "query": {"bool": query},
                "sort": [{"asset_id": "asc"}, {"start_ms": "asc"}, {"end_ms": "desc"}],
            },
            lifecycle=True,
        )
        return [hit.get("_source") or {} for hit in _hits(response)], _total(response)
