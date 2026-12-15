"""OpenSearch read adapter for entity attribute search.

Backs ``GET /entities`` and ``GET /entities/search`` and the entity page's relationship
sections, all against the tenant's ``entities`` content index read through
``entities_{t}_read``. Every call goes through ``content_indexes``, which adds the
``tenant_id`` and ``document_kind`` filters; entity documents are kind ``entity``, and every
edge (asset-sourced links included) is kind ``relationship``, told apart by ``source_type``.
The client comes from the opensearch-client Lambda layer attached to the API function.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.edge_time import edge_parts, edge_time_seconds
from domain.identity import VISIBLE_LIFECYCLE_STATES
from domain.metadata_fields import (
    QueryField,
    SortSpec,
    facet_aggregation,
    facet_buckets,
    field_filter_clauses,
    sort_clauses,
)

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family, MultiSearchTarget

logger = Logger()

_FAMILY = Family.ENTITIES
_ENTITY = DocumentKind.ENTITY
_EDGE = DocumentKind.RELATIONSHIP

#: The ``source_type`` of an asset-sourced edge.
ASSET_SOURCE = "asset"
#: An asset-sourced edge, and its complement (an entity-to-entity relationship).
_ASSET_EDGE: dict[str, Any] = {"term": {"source_type": ASSET_SOURCE}}
_ENTITY_EDGE: dict[str, Any] = {"bool": {"must_not": [_ASSET_EDGE]}}

#: Statuses the default queries never return: Trash and an in-progress purge. Expressed as
#: ``must_not`` on the value, never a positive allowlist, so a document with no ``status``
#: stays visible.
HIDDEN_STATUSES: tuple[str, ...] = ("deleted", "purging")

# Bounded terms-agg bucket count for the context summary. 100 distinct
# relationship types / asset types per entity is far beyond any real page;
# the cap keeps the single aggregation round trip bounded.
_CONTEXT_AGG_SIZE = 100

# A facet response must cover every catalog type in one request. Composite
# aggregation exposes ``after_key`` when this bound is insufficient; that is
# treated as unavailable rather than returning authoritative-looking partial
# counts. The catalog is operationally far below this ceiling.
_ENTITY_FACET_AGG_SIZE = 1000

# Fields searched by the free-text query. ``external_id_values`` is the flat
# "source:value" list the indexer emits so external ids match by value.
_SEARCH_FIELDS = ["name^2", "aliases", "external_id_values"]


class SearchUnavailableError(RuntimeError):
    """The index could not be searched — distinct from "nothing matched".

    Its own type because the two answers have opposite consequences for the
    caller. Identity dedup asks "does this person already exist?"; told "no", it
    mints. An unsearchable index returning an empty list therefore manufactures a
    duplicate identity on every run, silently, and the more content is processed
    the worse it gets. Raising instead makes a deployment fault look like one.
    """


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def _entity_query(
    tenant_id: str,
    *,
    query: str,
    entity_type: str | None,
    entity_types: list[str] | None,
    status: str | None,
    identity_kind: str | None,
    identity_kinds: list[str] | None,
    verification_state: str | None,
    lifecycle_states: frozenset[str] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The ``must`` and ``filter`` clauses shared by search and browse."""
    must: list[dict[str, Any]] = []
    if query:
        must.append(
            {"multi_match": {"query": query, "fields": _SEARCH_FIELDS, "fuzziness": "AUTO"}}
        )
    else:
        must.append({"match_all": {}})

    filters: list[dict[str, Any]] = [{"term": {"tenant_id": tenant_id}}]
    if entity_type:
        filters.append({"term": {"entity_type_id": entity_type}})
    if entity_types:
        filters.append({"terms": {"entity_type_id": list(entity_types)}})
    if status:
        filters.append({"term": {"status": status}})
    if identity_kind:
        filters.append({"term": {"identity_kind": identity_kind}})
    if identity_kinds:
        filters.append({"terms": {"identity_kind": list(identity_kinds)}})
    if verification_state:
        filters.append({"term": {"verification_state": verification_state}})
    if lifecycle_states is not None:
        filters.append(
            {
                "bool": {
                    "should": [
                        {"terms": {"lifecycle_state": sorted(lifecycle_states)}},
                        {"bool": {"must_not": {"exists": {"field": "lifecycle_state"}}}},
                    ],
                    "minimum_should_match": 1,
                }
            }
        )

    return must, filters


def _edges(tenant_id: str, *bodies: dict[str, Any]) -> list[dict[str, Any]]:
    """One ``msearch`` of relationship documents, one sub-request per body, in order."""
    response = content_indexes.msearch(
        _client(),
        [MultiSearchTarget(_FAMILY, _EDGE, body) for body in bodies],
        tenant=tenant_id,
        lifecycle=False,
    )
    return list((response or {}).get("responses") or [])


def _search(tenant_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """One search; every failure is :class:`SearchUnavailableError`.

    A timeout, a refused connection, a shard failure and a missing index all mean the same
    to the caller: the projection cannot answer, and an empty list would be a lie (see the
    class docstring). By-id reads never come through here, so they keep working.
    """
    try:
        response = content_indexes.search(
            _client(), _FAMILY, _ENTITY, tenant=tenant_id, body=body, lifecycle=False
        )
    except Exception as exc:  # noqa: BLE001
        message = str(exc).lower()
        if "index_not_found" in message or "no such index" in message:
            raise SearchUnavailableError(
                f"tenant {tenant_id!r}'s entities index does not exist — the caller cannot "
                "distinguish this from 'no match', so it is raised rather than "
                "returned as an empty result set"
            ) from exc
        raise SearchUnavailableError(f"entity search failed: {type(exc).__name__}") from exc
    if isinstance(response, dict) and (
        response.get("timed_out") or int((response.get("_shards") or {}).get("failed", 0))
    ):
        raise SearchUnavailableError("entity search was incomplete (timeout or failed shards)")
    return response


def _hidden_status_clause(status: str | None) -> list[dict[str, Any]]:
    """``must_not`` for default queries; an explicit ``status`` opts in to that status."""
    return [] if status else [{"terms": {"status": list(HIDDEN_STATUSES)}}]


#: Browse order: most recently updated first, ``entity_id`` as the unique
#: tiebreaker ``search_after`` needs. The cursor carries both values.
_BROWSE_SORT: list[dict[str, Any]] = [
    {"updated_at": {"order": "desc", "missing": "_last"}},
    {"entity_id": {"order": "asc"}},
]

#: Trash order: soonest purge first, then id.
_TRASH_SORT: list[dict[str, Any]] = [
    {"purge_at": {"order": "asc", "missing": "_last"}},
    {"entity_id": {"order": "asc"}},
]


def browse_entities(
    tenant_id: str,
    *,
    entity_type: str | None = None,
    entity_types: list[str] | None = None,
    status: str | None = None,
    identity_kind: str | None = None,
    identity_kinds: list[str] | None = None,
    verification_state: str | None = None,
    lifecycle_states: frozenset[str] | None = None,
    field_filters: dict[str, list[Any]] | None = None,
    fields: dict[str, QueryField] | None = None,
    sort: SortSpec | None = None,
    limit: int = 50,
    cursor: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[Any] | None]:
    """Cursor-paged entity browse from the search projection, newest update first.

    ``field_filters`` (validated against ``fields``, the type's queryable fields) narrow
    by the entity type's own metadata; ``sort`` replaces the default order (see
    :func:`domain.metadata_fields.sort_clauses`). The cursor is always two values: the
    sort key, then ``entity_id``.

    Product browse reads OpenSearch: DynamoDB is entity-rooted
    and has no tenant-wide listing. Filtering happens before paging, so a page is
    never short because hidden rows were dropped afterwards. Deleted and purging
    entities are excluded unless ``status`` asks for them. Sorted ``updated_at`` descending,
    then ``entity_id`` ascending; the returned cursor is that pair.

    Returns ``(documents, next_search_after)``; ``None`` means no more pages.
    """
    must, filters = _entity_query(
        tenant_id,
        query="",
        entity_type=entity_type,
        entity_types=entity_types,
        status=status,
        identity_kind=identity_kind,
        identity_kinds=identity_kinds,
        verification_state=verification_state,
        lifecycle_states=lifecycle_states,
    )
    if field_filters:
        filters.extend(field_filter_clauses(field_filters, fields or {}))
    bool_query: dict[str, Any] = {"must": must, "filter": filters}
    if hidden := _hidden_status_clause(status):
        bool_query["must_not"] = hidden
    body: dict[str, Any] = {
        "size": limit + 1,
        "query": {"bool": bool_query},
        "sort": sort_clauses(sort) if sort else _BROWSE_SORT,
        "track_total_hits": False,
    }
    if cursor:
        body["search_after"] = cursor
    hits = _search(tenant_id, body).get("hits", {}).get("hits", [])
    page = hits[:limit]
    more = len(hits) > limit and page
    return [h.get("_source", {}) for h in page], (
        list(page[-1].get("sort") or []) if more else None
    )


def search_entities(
    tenant_id: str,
    *,
    query: str = "",
    entity_type: str | None = None,
    entity_types: list[str] | None = None,
    status: str | None = None,
    identity_kind: str | None = None,
    identity_kinds: list[str] | None = None,
    verification_state: str | None = None,
    lifecycle_states: frozenset[str] | None = None,
    field_filters: dict[str, list[Any]] | None = None,
    fields: dict[str, QueryField] | None = None,
    sort: SortSpec | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Attribute-search entities for a tenant, returning the index documents.

    ``field_filters`` and ``sort`` work as in :func:`browse_entities`; without ``sort``
    the hits are relevance-ranked.

    Args:
        tenant_id: Caller's tenant (always applied as a filter term).
        query: Free-text query over name / aliases / external ids.
        entity_type: Optional single ``entity_type_id`` filter.
        entity_types: Optional allowed-set filter (``terms``) — the link-target
            constraint (a relationship type's ``target_types``).
            Composes (AND) with ``entity_type`` when both are given.
        status: Optional ``status`` filter.
        identity_kind: Optional ``identity_kind`` filter.
        identity_kinds: Optional allowed-SET ``identity_kind`` filter — the link
            target's kind constraint. ``portrays`` declares
            ``target_types=["person"]``, so ``entity_types`` alone cannot exclude
            the humans; without this the picker offers every person and the link
            422s at submit. Composes (AND) with ``identity_kind``. A document with
            no ``identity_kind`` is excluded, matching link-time enforcement: an
            identity whose kind was never established does not satisfy a
            constraint on it.
        verification_state: Optional ``verification_state`` filter.
        lifecycle_states: Allowed ``lifecycle_state`` values. ``None`` applies no
            restriction; the caller normally passes the visible set so ``draft``
            and ``merged`` are excluded. Documents with no ``lifecycle_state`` at
            all (locations, and anything predating the identity model) are
            included — the filter must not silently hide every non-person entity.
        limit: Max hits.

    Returns:
        A list of ``_source`` documents.

    Raises:
        SearchUnavailableError: when the index cannot be searched. This is NOT
            the same as "no match", and conflating them is expensive: the caller
            that matters most is identity dedup, and a missing index answering
            "nothing matched" makes every run mint a fresh duplicate of the same
            person. An absent index is a deployment fault; it should stop the
            caller, not quietly change its answer.
    """
    must, filters = _entity_query(
        tenant_id,
        query=query,
        entity_type=entity_type,
        entity_types=entity_types,
        status=status,
        identity_kind=identity_kind,
        identity_kinds=identity_kinds,
        verification_state=verification_state,
        lifecycle_states=lifecycle_states,
    )
    if field_filters:
        filters.extend(field_filter_clauses(field_filters, fields or {}))
    bool_query: dict[str, Any] = {"must": must, "filter": filters}
    if hidden := _hidden_status_clause(status):
        bool_query["must_not"] = hidden
    body: dict[str, Any] = {"size": limit, "query": {"bool": bool_query}}
    if sort:
        body["sort"] = sort_clauses(sort)
    response = _search(tenant_id, body)
    return [hit.get("_source", {}) for hit in response.get("hits", {}).get("hits", [])]


def search_trash(
    tenant_id: str,
    *,
    query: str = "",
    limit: int = 50,
    cursor: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[Any] | None]:
    """Trash entries by name, from the minimal documents Trash keeps.

    Only ``status = deleted``: a purging entity is no longer restorable and is not
    listed. Matches ``name`` (and nothing else; the minimal document carries no aliases).
    Sorted by ``purge_at`` ascending, then ``entity_id``; the cursor is that pair.

    Raises:
        SearchUnavailableError: the projection cannot answer. The unqueried Trash list
            (``GSI_TRASH``) is authoritative and does not depend on it.
    """
    must: list[dict[str, Any]] = (
        [{"match": {"name": {"query": query, "fuzziness": "AUTO"}}}]
        if query
        else [{"match_all": {}}]
    )
    body: dict[str, Any] = {
        "size": limit + 1,
        "query": {
            "bool": {
                "must": must,
                "filter": [{"term": {"tenant_id": tenant_id}}, {"term": {"status": "deleted"}}],
            }
        },
        "sort": _TRASH_SORT,
        "track_total_hits": False,
    }
    if cursor:
        body["search_after"] = cursor
    hits = _search(tenant_id, body).get("hits", {}).get("hits", [])
    page = hits[:limit]
    more = len(hits) > limit and page
    return [h.get("_source", {}) for h in page], (
        list(page[-1].get("sort") or []) if more else None
    )


def entity_facet_counts(tenant_id: str) -> dict[str, Any]:
    """Return default-visible entity totals from the tenant search projection.

    A true empty tenant returns zero counts. Any unavailable, timed-out,
    partially failed, malformed, or truncated projection response raises
    :class:`SearchUnavailableError` so callers never fabricate zero.
    """
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "filter": [
                    {"term": {"tenant_id": tenant_id}},
                    {
                        "bool": {
                            "should": [
                                {"terms": {"lifecycle_state": sorted(VISIBLE_LIFECYCLE_STATES)}},
                                {"bool": {"must_not": {"exists": {"field": "lifecycle_state"}}}},
                            ],
                            "minimum_should_match": 1,
                        }
                    },
                ],
                "must_not": [{"terms": {"status": list(HIDDEN_STATUSES)}}],
            }
        },
        "aggs": {
            "by_type": {
                "composite": {
                    "size": _ENTITY_FACET_AGG_SIZE,
                    "sources": [{"entity_type": {"terms": {"field": "entity_type_id"}}}],
                }
            }
        },
    }

    try:
        response = content_indexes.search(
            _client(), _FAMILY, _ENTITY, tenant=tenant_id, body=body, lifecycle=False
        )
        if response.get("timed_out"):
            raise SearchUnavailableError("entity facet search timed out")
        if int((response.get("_shards") or {}).get("failed", 0)):
            raise SearchUnavailableError("entity facet search returned failed shards")

        hits = response.get("hits")
        aggregation = (response.get("aggregations") or {}).get("by_type")
        if not isinstance(hits, dict) or not isinstance(aggregation, dict):
            raise SearchUnavailableError("entity facet response is incomplete")
        total_raw = hits.get("total")
        buckets = aggregation.get("buckets")
        if total_raw is None or not isinstance(buckets, list):
            raise SearchUnavailableError("entity facet response is malformed")
        if len(buckets) >= _ENTITY_FACET_AGG_SIZE and aggregation.get("after_key"):
            raise SearchUnavailableError(
                "entity facet aggregation exceeded its one-request completeness bound"
            )
        total = int(total_raw.get("value", 0)) if isinstance(total_raw, dict) else int(total_raw)

        by_type: list[dict[str, Any]] = []
        for bucket in buckets:
            key = bucket.get("key") if isinstance(bucket, dict) else None
            entity_type_id = key.get("entity_type") if isinstance(key, dict) else None
            count = bucket.get("doc_count") if isinstance(bucket, dict) else None
            if not isinstance(entity_type_id, str) or count is None:
                raise SearchUnavailableError("entity facet bucket is malformed")
            by_type.append({"entity_type_id": entity_type_id, "count": int(count)})

        if sum(entry["count"] for entry in by_type) != total:
            raise SearchUnavailableError(
                "entity facet aggregation does not account for every visible entity"
            )
        return {"total": total, "by_type": by_type}
    except SearchUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001 — dependency faults share one unavailable contract
        raise SearchUnavailableError("entity facet projection is unavailable") from exc


def entity_field_facets(
    tenant_id: str,
    *,
    entity_type: str,
    fields: dict[str, QueryField],
    field_filters: dict[str, list[Any]] | None = None,
    lifecycle_states: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Value counts for each filterable field of one entity type, and the matching total.

    Counts default-visible entities of ``entity_type`` (Trash and purging excluded). A
    field's counts apply every OTHER field's selection but not its own, so choosing
    France still lists the other countries and what each would add. ``total`` applies
    every selection. Up to 50 values per field, most frequent first.

    Raises:
        SearchUnavailableError: the projection cannot answer.
    """
    must, filters = _entity_query(
        tenant_id,
        query="",
        entity_type=entity_type,
        entity_types=None,
        status=None,
        identity_kind=None,
        identity_kinds=None,
        verification_state=None,
        lifecycle_states=lifecycle_states,
    )
    body = {
        "size": 0,
        "track_total_hits": False,
        "query": {
            "bool": {"must": must, "filter": filters, "must_not": _hidden_status_clause(None)}
        },
        "aggs": facet_aggregation(fields, field_filters or {}),
    }
    response = _search(tenant_id, body)
    return facet_buckets(response.get("aggregations") or {}, fields)


def asset_link_art(tenant_id: str, primary_by_entity: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Batch-resolve primary-asset art (thumbnail + asset type) per entity.

    ``primary_by_entity`` maps ``entity_id → primary_asset_id``. One bounded
    ``search`` of the asset-sourced edges answers the whole page: one clause per exact
    (entity, its own primary) PAIR. Pairing matters — two
    independent ``terms`` filters would match the cross product of the page's
    entities and the page's assets, and because ``size`` is applied before the
    mismatches are discarded, a page where one asset is linked to many entities
    could push legitimate pairs outside the window and silently lose thumbnails.

    Returns ``entity_id → {"thumbnail", "asset_type", "relationship_id",
    "relationship_type", "start_time", "end_time", "guest_start_time", "parts"}``. The
    first two are read from ``source_display``, the same projection snapshot the Related
    Assets section
    renders — so the card and the section can never disagree about what an
    asset looks like. The ASSET TYPE is what lets an entity card render typed
    art (a video primary asset arms the pooled stamp player) instead of
    guessing from the thumbnail; it is carried even when the thumbnail is
    still ``None`` — a video whose poster the pipeline has not produced yet is
    still playable art, not a monogram. The snapshot refreshes on asset events
    including ``RepresentationRegistered`` (see ``workers/project_read_plane``),
    which is what makes "the thumbnail appears once the pipeline has produced
    it" a read-time property.

    The EDGE fields come from the same document, which is why they cost no extra round
    trip: the projection carries the link's ``relationship_type`` and its metadata
    verbatim as ``edge_metadata`` (``domain/read_plane.build_relationship_doc``), and
    ``edge_metadata.startTime`` is
    where a producer records WHERE in the asset this entity sits. A card renders that as
    the cue for its inline player, so an interview's card opens on the interview instead
    of on the programme's first frame. Among several links between the same pair — a
    person who speaks eleven times is eleven edges — the EARLIEST in point wins, which is
    the same rule ``GET /entities/{id}`` applies, read through the same
    ``edge_time_seconds``.

    Degrades to an EMPTY mapping (callers render monograms) on a missing
    index or a search fault: a list page must never 500 because thumbnails
    are momentarily unresolvable. That is the opposite posture from
    ``search_entities``' raise-on-absent-index, and deliberately so — a
    missing thumbnail is honest degradation, a fabricated "no match" in
    identity dedup is not.
    """
    if not primary_by_entity:
        return {}
    # Match the exact (entity, its own primary) PAIRS. Two independent `terms` filters
    # would match the cross product — any page entity against any page primary — and
    # while the loop below discards the mismatches, the `size` cap is applied by
    # OpenSearch BEFORE they are discarded. Where one asset is linked to many entities
    # the cross product is far larger than the page, so legitimate pairs could fall
    # outside the window and those cards silently lost their thumbnail. Pairing in the
    # query makes every returned doc relevant, so the cap bounds what it looks like it
    # bounds.
    #
    # At most one clause per entity on the page (the API caps a page at 100), so this
    # stays comfortably inside `indices.query.bool.max_clause_count`.
    pair_clauses = [
        {
            "bool": {
                "filter": [{"term": {"target_id": entity_id}}, {"term": {"source_id": asset_id}}]
            }
        }
        for entity_id, asset_id in sorted(primary_by_entity.items())
    ]
    body = {
        # One doc per (entity, asset, relationship), so an entity linked to its primary
        # via several relationship types yields duplicates — size them in.
        "size": min(10 * len(primary_by_entity), 1000),
        "_source": [
            "target_id",
            "source_id",
            "source_display.thumbnail",
            "source_display.type",
            "relationship_id",
            "relationship_type",
            "edge_metadata",
        ],
        "query": {
            "bool": {
                "filter": [_ASSET_EDGE],
                "should": pair_clauses,
                "minimum_should_match": 1,
            }
        },
    }
    try:
        response = content_indexes.search(
            _client(), _FAMILY, _EDGE, tenant=tenant_id, body=body, lifecycle=False
        )
    except Exception as exc:  # noqa: BLE001 — degrade honestly, never fail the page
        logger.warning(
            "asset-link art lookup failed; serving monograms",
            extra={"tenant_id": tenant_id, "error": str(exc)},
        )
        return {}

    art: dict[str, dict[str, Any]] = {}
    for hit in (response.get("hits", {}) or {}).get("hits", []) or []:
        source = hit.get("_source") or {}
        entity_id = str(source.get("target_id") or "")
        if primary_by_entity.get(entity_id) != source.get("source_id"):
            continue
        display = source.get("source_display") or {}
        thumbnail = display.get("thumbnail")
        existing = art.get(entity_id)
        metadata = source.get("edge_metadata") or {}
        start_time = metadata.get("startTime", metadata.get("start_time"))
        end_time = metadata.get("endTime", metadata.get("end_time"))
        guest_start_time = metadata.get("guestStartTime", metadata.get("guest_start_time"))
        parts = edge_parts(metadata.get("parts"))
        # First hit wins, EXCEPT that a duplicate doc carrying a thumbnail
        # upgrades one that did not (the same pair can project under several
        # relationship types, and only ordering luck decides which arrives first).
        if existing is None or (not existing.get("thumbnail") and thumbnail):
            art[entity_id] = {
                "thumbnail": str(thumbnail) if thumbnail else None,
                "asset_type": str(display["type"]) if display.get("type") else None,
                "relationship_id": source.get("relationship_id") or None,
                "relationship_type": source.get("relationship_type") or None,
                "start_time": start_time,
                "end_time": end_time,
                "guest_start_time": guest_start_time,
                "parts": parts,
            }
            continue
        # A duplicate pair: keep the EARLIEST in point, so a person who speaks several
        # times in one asset cues to their first appearance. An untimed edge never
        # displaces a timed one, and the times stay VERBATIM on the wire — this only
        # decides which edge is reported.
        incoming = edge_time_seconds(start_time)
        if incoming is None:
            continue
        current = edge_time_seconds(existing.get("start_time"))
        if current is None or incoming < current:
            existing.update(
                {
                    "relationship_id": source.get("relationship_id") or None,
                    "relationship_type": source.get("relationship_type") or None,
                    "start_time": start_time,
                    "end_time": end_time,
                    "guest_start_time": guest_start_time,
                    "parts": parts,
                }
            )
    return art


def _empty_context_counts() -> dict[str, Any]:
    """The degrade-honestly shape when the read-plane indexes don't exist yet."""
    return {"relationships": [], "assets": {"total": 0, "by_type": []}}


def _direction_buckets(aggs: dict[str, Any], key: str, direction: str) -> list[dict[str, Any]]:
    """Flatten one filter>terms agg into ``{relationship_type, direction, count}`` rows."""
    buckets = (((aggs.get(key) or {}).get("types") or {}).get("buckets")) or []
    return [
        {
            "relationship_type": bucket.get("key", ""),
            "direction": direction,
            "count": int(bucket.get("doc_count", 0)),
        }
        for bucket in buckets
    ]


def context_summary_counts(tenant_id: str, entity_id: str) -> dict[str, Any]:
    """Per-(relationshipType, direction) + per-assetType counts in ONE round trip.

    One ``msearch`` of the tenant's relationship documents, two sub-requests:

    - **entity edges**: ``size: 0``, (source_id=X OR target_id=X), with two filter>terms
      aggs — ``outgoing`` (source_id=X → terms on ``relationship_type``) and ``incoming``
      (target_id=X → same).
    - **asset-sourced edges**: ``size: 0``, target_id=X, with a ``by_type`` terms agg on
      ``source_display.type`` plus the total from ``hits.total``.

    Tombstones COUNT (they render as tombstone rows), so no tombstone filter is applied.

    Returns ``{relationships: [{relationship_type, direction, count}],
    assets: {total, by_type: [{asset_type, count}]}}``. A missing index
    (projection not yet provisioned) degrades honestly to empty counts.
    """
    relationships_body = {
        "size": 0,
        "query": {
            "bool": {
                "filter": [
                    _ENTITY_EDGE,
                    {
                        "bool": {
                            "should": [
                                {"term": {"source_id": entity_id}},
                                {"term": {"target_id": entity_id}},
                            ],
                            "minimum_should_match": 1,
                        }
                    },
                ]
            }
        },
        "aggs": {
            "outgoing": {
                "filter": {"term": {"source_id": entity_id}},
                "aggs": {
                    "types": {"terms": {"field": "relationship_type", "size": _CONTEXT_AGG_SIZE}}
                },
            },
            "incoming": {
                "filter": {"term": {"target_id": entity_id}},
                "aggs": {
                    "types": {"terms": {"field": "relationship_type", "size": _CONTEXT_AGG_SIZE}}
                },
            },
        },
    }
    asset_links_body = {
        "size": 0,
        "track_total_hits": True,
        "query": {"bool": {"filter": [_ASSET_EDGE, {"term": {"target_id": entity_id}}]}},
        "aggs": {"by_type": {"terms": {"field": "source_display.type", "size": _CONTEXT_AGG_SIZE}}},
    }

    try:
        responses = _edges(tenant_id, relationships_body, asset_links_body)
    except Exception as exc:  # noqa: BLE001 — mirror search_entities' absent-index degrade
        message = str(exc).lower()
        if "index_not_found" in message or "no such index" in message:
            return _empty_context_counts()
        raise

    result = _empty_context_counts()

    rel_response = responses[0] if len(responses) > 0 else {}
    if rel_response.get("error"):
        # Degrade that half honestly (empty counts) but never silently —
        # a projection-side failure must be observable.
        logger.warning(
            "context-summary msearch response errored; serving empty relationship counts",
            extra={"tenant_id": tenant_id, "error": rel_response.get("error")},
        )
    else:
        aggs = rel_response.get("aggregations") or {}
        result["relationships"] = _direction_buckets(aggs, "outgoing", "outgoing") + (
            _direction_buckets(aggs, "incoming", "incoming")
        )

    links_response = responses[1] if len(responses) > 1 else {}
    if links_response.get("error"):
        logger.warning(
            "context-summary msearch response errored; serving empty asset counts",
            extra={"tenant_id": tenant_id, "error": links_response.get("error")},
        )
    else:
        total = ((links_response.get("hits") or {}).get("total")) or {}
        buckets = (
            ((links_response.get("aggregations") or {}).get("by_type") or {}).get("buckets")
        ) or []
        result["assets"] = {
            "total": int(total.get("value", 0)) if isinstance(total, dict) else int(total or 0),
            "by_type": [
                {"asset_type": b.get("key", ""), "count": int(b.get("doc_count", 0))}
                for b in buckets
            ],
        }

    return result


# ---------------------------------------------------------------------------
# Graph schema statistics (agent graph search)
# ---------------------------------------------------------------------------

#: Distinct relationship types / endpoint types read in one aggregation. A tenant's
#: vocabulary is operationally far below these; a bucket list that reaches the cap is
#: reported as truncated rather than presented as complete.
_GRAPH_TYPE_AGG_SIZE = 200
_GRAPH_ENDPOINT_AGG_SIZE = 50
#: Edges sampled per relationship type to report which metadata keys it carries.
#: Metadata is stored in ``_source`` but not indexed, so keys can only be sampled.
_GRAPH_METADATA_SAMPLE = 20


def _metadata_keys(bucket: dict[str, Any]) -> list[str]:
    hits = (((bucket.get("sample") or {}).get("hits") or {}).get("hits")) or []
    keys: set[str] = set()
    for hit in hits:
        metadata = (hit.get("_source") or {}).get("edge_metadata")
        if isinstance(metadata, dict):
            keys.update(str(k) for k in metadata)
    return sorted(keys)


def graph_edge_statistics(tenant_id: str) -> dict[str, Any]:
    """Observed edges per relationship type, in ONE ``msearch`` of the relationship documents.

    - **entity edges** (entity to entity): per type, the edge count, the observed
      ``(source_type, target_type)`` pairs with counts, and the metadata keys seen on a
      sample of edges.
    - **asset-sourced edges** (asset to entity): per type, the edge count, the number of
      distinct assets, and the sampled metadata keys.

    What the catalog *allows* and what the tenant's data *holds* differ (``mentions``
    allows four target types; a news tenant may only have people and places), and a
    planner needs the second. Tombstones count, as in the context summary.

    Returns ``{"relationships": [...], "assetLinks": [...], "truncated": bool}``.
    Raises :class:`SearchUnavailableError` when either half fails: a schema with
    silently missing edges would send the planner down the wrong path.
    """
    sample = {
        "top_hits": {"size": _GRAPH_METADATA_SAMPLE, "_source": {"includes": ["edge_metadata"]}}
    }
    relationships_body = {
        "size": 0,
        "query": {"bool": {"filter": [_ENTITY_EDGE]}},
        "aggs": {
            "types": {
                "terms": {"field": "relationship_type", "size": _GRAPH_TYPE_AGG_SIZE},
                "aggs": {
                    "sources": {
                        "terms": {"field": "source_type", "size": _GRAPH_ENDPOINT_AGG_SIZE},
                        "aggs": {
                            "targets": {
                                "terms": {"field": "target_type", "size": _GRAPH_ENDPOINT_AGG_SIZE}
                            }
                        },
                    },
                    "sample": sample,
                },
            }
        },
    }
    asset_links_body = {
        "size": 0,
        "query": {"bool": {"filter": [_ASSET_EDGE]}},
        "aggs": {
            "types": {
                "terms": {"field": "relationship_type", "size": _GRAPH_TYPE_AGG_SIZE},
                "aggs": {
                    "assets": {"cardinality": {"field": "source_id"}},
                    "entities": {"cardinality": {"field": "target_id"}},
                    "sample": sample,
                },
            }
        },
    }
    try:
        responses = _edges(tenant_id, relationships_body, asset_links_body)
    except Exception as exc:
        raise SearchUnavailableError(f"graph edge statistics unavailable: {exc}") from exc

    if len(responses) != 2:
        raise SearchUnavailableError("graph edge statistics response is incomplete")
    for index, part in zip(("entity edges", "asset edges"), responses, strict=True):
        if part.get("error") or part.get("timed_out"):
            raise SearchUnavailableError(
                f"graph edge statistics failed on {index}: {part.get('error') or 'timed out'}"
            )

    def buckets(part: dict[str, Any]) -> list[dict[str, Any]]:
        return (((part.get("aggregations") or {}).get("types") or {}).get("buckets")) or []

    rel_buckets, link_buckets = buckets(responses[0]), buckets(responses[1])
    relationships = [
        {
            "relationshipType": str(b.get("key", "")),
            "count": int(b.get("doc_count", 0)),
            "endpoints": [
                {
                    "sourceType": str(src.get("key", "")),
                    "targetType": str(tgt.get("key", "")),
                    "count": int(tgt.get("doc_count", 0)),
                }
                for src in ((b.get("sources") or {}).get("buckets") or [])
                for tgt in ((src.get("targets") or {}).get("buckets") or [])
            ],
            "metadataKeys": _metadata_keys(b),
        }
        for b in rel_buckets
    ]
    asset_links = [
        {
            "relationshipType": str(b.get("key", "")),
            "count": int(b.get("doc_count", 0)),
            "assets": int((b.get("assets") or {}).get("value", 0)),
            "entities": int((b.get("entities") or {}).get("value", 0)),
            "metadataKeys": _metadata_keys(b),
        }
        for b in link_buckets
    ]
    truncated = (
        len(rel_buckets) >= _GRAPH_TYPE_AGG_SIZE or len(link_buckets) >= _GRAPH_TYPE_AGG_SIZE
    )
    return {"relationships": relationships, "assetLinks": asset_links, "truncated": truncated}


# ---------------------------------------------------------------------------
# Section rows
# ---------------------------------------------------------------------------

#: Direction → the endpoint term field its rows filter on. These are EXACTLY
#: the fields context_summary_counts' direction agg-halves filter on, so a
#: section's total always equals the summary badge that opened it (count=list).
_DIRECTION_ENDPOINT_FIELD = {"outgoing": "source_id", "incoming": "target_id"}

#: Direction → the counterpart display block (the 1.4 doc carries both sides).
_DIRECTION_COUNTERPART_DISPLAY = {"outgoing": "target_display", "incoming": "source_display"}

#: Logical sort vocabulary accepted by the section readers.
_SECTION_SORT_FIELDS = ("created_at", "title")


def _section_rows(
    tenant_id: str,
    filters: list[dict[str, Any]],
    *,
    title_sort_path: str,
    sort_field: str,
    sort_order: str,
    page_size: int,
    search_after: list[Any] | None,
    text: dict[str, Any] | None = None,
    must_not: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[Any] | None, int]:
    """Shared search mechanics for the two section-row readers.

    One ``search`` of the relationship documents with ``track_total_hits`` so the page's
    ``total`` comes from the SAME filtered query as its rows (count=list),
    sorted on the mapped field plus a ``relationship_id asc`` tiebreak
    (every doc carries a unique relationship_id → deterministic
    ``search_after`` pagination). NO tombstone filter is ever applied
    (dangling endpoints render as tombstone rows).

    Returns ``(rows, next_search_after, total)`` where ``next_search_after``
    is the last hit's ``sort`` array when the page is full (more may exist),
    else ``None``. A missing index (projection not yet provisioned) degrades
    honestly to ``([], None, 0)``, mirroring context_summary_counts.
    """
    if sort_field not in _SECTION_SORT_FIELDS:
        raise ValueError(f"sort_field must be one of {sorted(_SECTION_SORT_FIELDS)}")
    mapped_field = title_sort_path if sort_field == "title" else "created_at"

    body: dict[str, Any] = {
        "size": page_size,
        "track_total_hits": True,
        "query": {
            "bool": {
                "filter": filters,
                **({"must": [text]} if text else {}),
                **({"must_not": must_not} if must_not else {}),
            }
        },
        "sort": [
            {mapped_field: {"order": sort_order}},
            {"relationship_id": {"order": "asc"}},
        ],
    }
    if search_after is not None:
        body["search_after"] = search_after

    try:
        response = content_indexes.search(
            _client(), _FAMILY, _EDGE, tenant=tenant_id, body=body, lifecycle=False
        )
    except Exception as exc:  # noqa: BLE001 — mirror search_entities' absent-index degrade
        message = str(exc).lower()
        if "index_not_found" in message or "no such index" in message:
            return [], None, 0
        raise

    hits = response.get("hits") or {}
    hit_list = hits.get("hits") or []
    rows = [hit.get("_source", {}) for hit in hit_list]
    total_raw = hits.get("total") or {}
    total = int(total_raw.get("value", 0)) if isinstance(total_raw, dict) else int(total_raw or 0)
    next_search_after = None
    if hit_list and len(hit_list) == page_size:
        next_search_after = hit_list[-1].get("sort")
    return rows, next_search_after, total


def section_relationship_rows(
    tenant_id: str,
    entity_id: str,
    relationship_type: str,
    direction: str,
    *,
    sort_field: str = "created_at",
    sort_order: str = "desc",
    page_size: int,
    search_after: list[Any] | None = None,
    counterpart_types: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[Any] | None, int]:
    """One (relationshipType, direction) section page of entity edges.

    The filter set is the SAME as ``context_summary_counts``' direction
    halves (entity edges + the direction's endpoint term + the type the agg
    bucketed on) — count=list by construction. ``title`` sorts on
    the counterpart display's keyword sub-field (target side for outgoing,
    source side for incoming).

    ``counterpart_types`` adds ONE ``terms`` filter on the counterpart display's
    ``type`` keyword (the target side for outgoing, the source side for
    incoming). A relationship type may legally reach several types — ``mentions``
    targets person, organization, location AND topic — and a section bound to it
    usually wants one. This is the only filter that makes the section's ``total``
    diverge from the context summary's per-type count, which is deliberate: the
    summary counts the RELATIONSHIP, the section counts what it SHOWS.
    """
    if direction not in _DIRECTION_ENDPOINT_FIELD:
        raise ValueError(f"direction must be one of {sorted(_DIRECTION_ENDPOINT_FIELD)}")
    filters: list[dict[str, Any]] = [
        _ENTITY_EDGE,
        {"term": {_DIRECTION_ENDPOINT_FIELD[direction]: entity_id}},
        {"term": {"relationship_type": relationship_type}},
    ]
    if counterpart_types:
        filters.append(
            {
                "terms": {
                    f"{_DIRECTION_COUNTERPART_DISPLAY[direction]}.type": list(counterpart_types)
                }
            }
        )
    return _section_rows(
        tenant_id,
        filters,
        title_sort_path=f"{_DIRECTION_COUNTERPART_DISPLAY[direction]}.title.keyword",
        sort_field=sort_field,
        sort_order=sort_order,
        page_size=page_size,
        search_after=search_after,
    )


#: How many first-hop counterparts a two-hop section starts from. The second hop is ONE
#: ``terms`` query over their ids, so this bounds that query's clause count; a page entity
#: with more first-hop neighbours than this reads the oldest ones and says so
#: (``first_hop_truncated``) rather than silently dropping the rest.
VIA_FIRST_HOP_LIMIT = 100

#: The endpoint a direction's rows are read FROM, per hop — the same pair as the one-hop
#: reader, named for the far side the second hop faces.
_DIRECTION_FAR_ID = {"outgoing": "target_id", "incoming": "source_id"}


@dataclass(frozen=True)
class ViaSectionPage:
    """One page of a two-hop section, plus what the route needs to shape it.

    ``intermediates`` maps each first-hop counterpart id to its display block, so a row can
    name the entity it was reached through. ``first_hop_truncated`` is ``True`` when the
    page entity had more first-hop counterparts than :data:`VIA_FIRST_HOP_LIMIT`.
    """

    rows: list[dict[str, Any]]
    next_search_after: list[Any] | None
    total: int
    intermediates: dict[str, dict[str, Any]]
    first_hop_truncated: bool


def section_via_rows(
    tenant_id: str,
    entity_id: str,
    relationship_type: str,
    direction: str,
    via_relationship_type: str,
    via_direction: str,
    *,
    sort_field: str = "created_at",
    sort_order: str = "desc",
    page_size: int,
    search_after: list[Any] | None = None,
    counterpart_types: list[str] | None = None,
) -> ViaSectionPage:
    """One page of a two-hop (``relationshipProfile.via``) section — two searches, bounded.

    First hop: up to :data:`VIA_FIRST_HOP_LIMIT` edges of ``relationship_type`` in
    ``direction`` from the page entity, oldest first, read with the SAME filters as a
    one-hop section (so the intermediates are exactly what that section would list).
    Second hop: ONE ``terms`` query for edges of ``via_relationship_type`` whose
    ``via_direction`` endpoint is one of those counterparts, paginated exactly like a
    one-hop section (sort whitelist, ``relationship_id`` tiebreak, ``search_after``) — so
    the cursor and the ``total`` are the second hop's. ``counterpart_types`` narrows the
    SECOND hop's far side: the rows the section shows.

    The page entity is never its own second-hop counterpart (a symmetric contract would
    otherwise route straight back to it). An empty first hop issues no second query.
    """
    for value in (direction, via_direction):
        if value not in _DIRECTION_ENDPOINT_FIELD:
            raise ValueError(f"direction must be one of {sorted(_DIRECTION_ENDPOINT_FIELD)}")

    first_rows, _next, first_total = section_relationship_rows(
        tenant_id,
        entity_id,
        relationship_type,
        direction,
        sort_field="created_at",
        sort_order="asc",
        page_size=VIA_FIRST_HOP_LIMIT,
    )
    far_id = _DIRECTION_FAR_ID[direction]
    far_display = _DIRECTION_COUNTERPART_DISPLAY[direction]
    intermediates: dict[str, dict[str, Any]] = {}
    for row in first_rows:
        counterpart_id = row.get(far_id)
        if counterpart_id and counterpart_id not in intermediates:
            intermediates[str(counterpart_id)] = dict(row.get(far_display) or {})
    truncated = first_total > len(first_rows)
    if not intermediates:
        return ViaSectionPage([], None, 0, {}, truncated)

    filters: list[dict[str, Any]] = [
        _ENTITY_EDGE,
        {"terms": {_DIRECTION_ENDPOINT_FIELD[via_direction]: sorted(intermediates)}},
        {"term": {"relationship_type": via_relationship_type}},
    ]
    via_display = _DIRECTION_COUNTERPART_DISPLAY[via_direction]
    if counterpart_types:
        filters.append({"terms": {f"{via_display}.type": list(counterpart_types)}})
    rows, next_search_after, total = _section_rows(
        tenant_id,
        filters,
        title_sort_path=f"{via_display}.title.keyword",
        sort_field=sort_field,
        sort_order=sort_order,
        page_size=page_size,
        search_after=search_after,
        must_not=[{"term": {_DIRECTION_FAR_ID[via_direction]: entity_id}}],
    )
    return ViaSectionPage(rows, next_search_after, total, intermediates, truncated)


def section_asset_rows(
    tenant_id: str,
    entity_id: str,
    *,
    asset_type: str | None = None,
    predicates: dict[str, Any] | None = None,
    sort_field: str = "created_at",
    sort_order: str = "desc",
    page_size: int,
    search_after: list[Any] | None = None,
    search: str | None = None,
) -> tuple[list[dict[str, Any]], list[Any] | None, int]:
    """One asset-section page: the entity's asset-sourced edges.

    Base filters are the SAME as ``context_summary_counts``' asset half
    (asset-sourced edges + target term — count=list). ``asset_type`` adds a term
    on ``source_display.type`` (the field the counts' by_type agg
    buckets on — fixed type-filter chips); ``predicates`` adds one term per
    ``predicates.{field}`` dotted sub-field of the flat_object mapping (the
    saved-filter chip substrate). ``search`` is word search over ``source_search_text``,
    the asset's title and string predicate values.
    """
    filters: list[dict[str, Any]] = [_ASSET_EDGE, {"term": {"target_id": entity_id}}]
    if asset_type:
        filters.append({"term": {"source_display.type": asset_type}})
    for field, value in (predicates or {}).items():
        filters.append({"term": {f"predicates.{field}": value}})
    text = (
        {"match": {"source_search_text": {"query": search, "operator": "and"}}}
        if search and search.strip()
        else None
    )
    return _section_rows(
        tenant_id,
        filters,
        title_sort_path="source_display.title.keyword",
        sort_field=sort_field,
        sort_order=sort_order,
        page_size=page_size,
        search_after=search_after,
        text=text,
    )


def link_totals(tenant_id: str, entity_id: str) -> tuple[int, int]:
    """``(relationship_count, asset_count)`` for one entity; see :func:`link_totals_many`."""
    return link_totals_many(tenant_id, [entity_id]).get(entity_id, (0, 0))


def link_totals_many(tenant_id: str, entity_ids: list[str]) -> dict[str, tuple[int, int]]:
    """``{entity_id: (relationship_count, asset_count)}`` in ONE ``msearch``.

    Counts are not stored on the entity or its search document:
    a link writes no counter, so it never contends with edits to the entity,
    and a list page cannot show a count that is older than the relationship documents. Both
    halves are terms aggregations restricted to the page's ids, so the cost is one
    request per page whatever its size. A relationship counts once for each endpoint
    on the page, the same as the context summary. Asset count is asset LINKS.

    A missing index degrades to zeros, like :func:`context_summary_counts`.
    """
    ids = sorted({i for i in entity_ids if i})
    if not ids:
        return {}
    size = len(ids)
    relationships_body = {
        "size": 0,
        "query": {
            "bool": {
                "filter": [
                    _ENTITY_EDGE,
                    {
                        "bool": {
                            "should": [
                                {"terms": {"source_id": ids}},
                                {"terms": {"target_id": ids}},
                            ],
                            "minimum_should_match": 1,
                        }
                    },
                ]
            }
        },
        "aggs": {
            "out": {"terms": {"field": "source_id", "include": ids, "size": size}},
            "in": {"terms": {"field": "target_id", "include": ids, "size": size}},
        },
    }
    asset_links_body = {
        "size": 0,
        "query": {"bool": {"filter": [_ASSET_EDGE, {"terms": {"target_id": ids}}]}},
        "aggs": {"by_entity": {"terms": {"field": "target_id", "include": ids, "size": size}}},
    }
    try:
        responses = _edges(tenant_id, relationships_body, asset_links_body) or [{}, {}]
    except Exception as exc:  # noqa: BLE001 — same absent-index degrade as the summary
        message = str(exc).lower()
        if "index_not_found" in message or "no such index" in message:
            return dict.fromkeys(ids, (0, 0))
        raise

    def buckets(resp: dict, name: str) -> dict[str, int]:
        if resp.get("error"):
            logger.warning(
                "link-count msearch response errored; serving zero counts",
                extra={"error": resp.get("error"), "agg": name},
            )
            return {}
        raw = ((resp.get("aggregations") or {}).get(name) or {}).get("buckets") or []
        return {str(b.get("key")): int(b.get("doc_count") or 0) for b in raw}

    rel = responses[0] if responses else {}
    links = responses[1] if len(responses) > 1 else {}
    outgoing, incoming = buckets(rel, "out"), buckets(rel, "in")
    assets = buckets(links, "by_entity")
    return {i: (outgoing.get(i, 0) + incoming.get(i, 0), assets.get(i, 0)) for i in ids}
