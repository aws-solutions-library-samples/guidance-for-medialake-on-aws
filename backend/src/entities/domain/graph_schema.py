"""The tenant's graph schema, as a planner reads it (agent graph search).

``GET /entities/graph/model`` answers "what can I ask this tenant's graph?": which
entity types exist and how many of each, which relationship types connect which
endpoint types, what the data actually holds for each (counts, observed endpoint
pairs, edge metadata keys), and which kinds of evidence tie an entity to a segment.

Entity and relationship types are tenant-defined, so an assistant that plans a
multi-hop query must read this rather than assume a vocabulary. Pure: the route
supplies the catalogs and the counts.
"""

from __future__ import annotations

from typing import Any

from domain.entity_types import EntityType
from domain.relationship_types import RelationshipType

#: The endpoint kind that is not an entity type.
ASSET_ENDPOINT = "asset"

#: How a segment is tied to an entity, in the order a planner should prefer them.
#: Written onto segment search documents as ``segment_entity_ids`` plus
#: ``segment_entity_evidence`` (``"<kind>:<entityId>"``).
SEGMENT_EVIDENCE_KINDS: tuple[dict[str, str], ...] = (
    {
        "kind": "appearance",
        "description": "The entity is seen in the segment: a face or on-screen name "
        "identified as them, or an appearance lane row naming them.",
    },
    {
        "kind": "speaker",
        "description": "The entity speaks in the segment: a speaker turn whose "
        "diarization speaker is attributed to them.",
    },
    {
        "kind": "mention",
        "description": "The segment's text names the entity, or the segment covers an "
        "interview or story that mentions them.",
    },
)


def _entity_type_entry(entity_type: EntityType, counts: dict[str, int] | None) -> dict[str, Any]:
    return {
        "id": entity_type.id,
        "displayName": entity_type.display_name,
        "pluralDisplayName": entity_type.plural_display_name,
        "origin": entity_type.origin,
        "count": None if counts is None else int(counts.get(entity_type.id, 0)),
    }


def _relationship_type_entry(
    relationship_type: RelationshipType,
    entity_edges: dict[str, dict[str, Any]] | None,
    asset_edges: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": relationship_type.id,
        "displayName": relationship_type.display_name,
        "reverseLabel": relationship_type.reverse_label,
        "sourceTypes": list(relationship_type.source_types),
        "targetTypes": list(relationship_type.target_types),
        "cardinality": relationship_type.cardinality,
        "hierarchy": relationship_type.hierarchy,
        "origin": relationship_type.origin,
    }
    if entity_edges is None or asset_edges is None:
        entry["observed"] = None
        return entry
    between_entities = entity_edges.get(relationship_type.id) or {}
    from_assets = asset_edges.get(relationship_type.id) or {}
    endpoints = [
        {"sourceType": e["sourceType"], "targetType": e["targetType"], "count": e["count"]}
        for e in between_entities.get("endpoints") or []
    ]
    if from_assets:
        # The asset-links plane does not carry the entity's type, so an asset edge is
        # reported against the catalog's allowed targets rather than a guessed one.
        endpoints.append(
            {"sourceType": ASSET_ENDPOINT, "targetType": None, "count": from_assets["count"]}
        )
    keys = sorted(
        set(between_entities.get("metadataKeys") or []) | set(from_assets.get("metadataKeys") or [])
    )
    entry["observed"] = {
        "count": int(between_entities.get("count", 0)) + int(from_assets.get("count", 0)),
        "assetCount": int(from_assets.get("assets", 0)),
        "endpoints": endpoints,
        "metadataKeys": keys,
    }
    return entry


def build_graph_schema(
    *,
    entity_types: list[EntityType],
    relationship_types: list[RelationshipType],
    entity_counts: dict[str, int] | None,
    edge_statistics: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble the schema payload.

    ``entity_counts`` (``{type_id: count}``) and ``edge_statistics`` (the read-plane
    aggregation) are ``None`` when their projection is unavailable. The catalog is
    still returned, with ``count`` / ``observed`` null and ``countsAvailable`` false,
    so a planner can tell "unknown" from "zero".

    An edge type present in the data but absent from the catalog (a type since
    deprecated, or written before it was published) is listed under
    ``unlistedRelationshipTypes`` instead of being dropped: the edges are still there
    and still traversable.
    """
    entity_edges = (
        None
        if edge_statistics is None
        else {r["relationshipType"]: r for r in edge_statistics.get("relationships") or []}
    )
    asset_edges = (
        None
        if edge_statistics is None
        else {r["relationshipType"]: r for r in edge_statistics.get("assetLinks") or []}
    )
    catalog_ids = {t.id for t in relationship_types}
    unlisted: list[dict[str, Any]] = []
    if entity_edges is not None and asset_edges is not None:
        for type_id in sorted((set(entity_edges) | set(asset_edges)) - catalog_ids):
            if not type_id:
                continue
            unlisted.append(
                {
                    "id": type_id,
                    "count": int((entity_edges.get(type_id) or {}).get("count", 0))
                    + int((asset_edges.get(type_id) or {}).get("count", 0)),
                }
            )

    return {
        "entityTypes": [_entity_type_entry(t, entity_counts) for t in entity_types],
        "relationshipTypes": [
            _relationship_type_entry(t, entity_edges, asset_edges) for t in relationship_types
        ],
        "unlistedRelationshipTypes": unlisted,
        "segmentEvidence": [dict(kind) for kind in SEGMENT_EVIDENCE_KINDS],
        "countsAvailable": entity_counts is not None and edge_statistics is not None,
        "truncated": bool((edge_statistics or {}).get("truncated")),
    }
