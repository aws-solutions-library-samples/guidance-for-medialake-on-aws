"""Read-time entity art resolution — shared by the list, detail, and section routes.

NOT a route module: like ``section_common``, it holds logic several routes share.

An entity's display ART (the card's media) resolves in precedence order:

1. **Explicit key art** — the type's Presentation Block ``thumbnail_field``
   binding resolved against the entity item (``domain.read_plane.resolve_binding``,
   the same four-arm walk the read-plane projector and the frontend's
   ``walkBinding`` use). This is the value the detail page's "Change key art"
   picker writes, so a curator's choice always wins. Key art is BY DEFINITION an
   image (a curated URL), so it carries no asset type. One non-image value is
   admitted: ``domain.key_art.MAP_KEY_ART``, the curator choosing the entity's own
   MAP over its assets — a hit for precedence (arm 2 is skipped) that resolves to
   ``thumbnail=None``, because the client draws that map itself from coordinates.
2. **The primary asset's art** — ``source_display.thumbnail`` AND
   ``source_display.type`` from the asset-sourced edge, batch-fetched
   in ONE OpenSearch query for the whole page
   (``infra.search_gateway.asset_link_art``). The type is what lets a card
   render TYPED art: a video primary asset means "poster + playable", not just
   "an image" — and it is carried even before the pipeline has produced a
   poster, because a playable video with a blank poster beats a monogram.
3. Nothing — the client renders its monogram. Never an error.

Resolution happens at READ time on purpose (no denormalized copy on the entity
row): asset thumbnails are produced asynchronously by pipelines, so a copy
taken at link time would freeze "no thumbnail yet" forever. Read-time lookup
means the entity picks the image up on the next fetch once the pipeline has
registered it, with no repair machinery. The PLAYABLE URL is deliberately NOT
resolved here either — ``POST /assets/{id}/resolve`` is the one source of truth
for "what is playable right now" (fresh, delivery-aware, signed) and the client
calls it lazily per armed card; this module only says what KIND of art to draw.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.key_art import is_map_key_art
from domain.read_plane import resolve_binding
from infra.repositories import EntityRepository, entity_type_partition_order
from infra.search_gateway import asset_link_art


@dataclass(frozen=True)
class EntityArt:
    """One entity's resolved display art.

    ``asset_type``/``asset_id`` are set only when the art CAME FROM the primary
    asset — explicit key art is a curated image and must never arm a player,
    whatever the primary asset's type happens to be.

    The ``edge_*`` fields describe the asset -> entity LINK that art came through, and
    they are set on the same condition: only when the art is the primary asset's. They
    are what lets a card cue its inline player to where this entity actually sits inside
    that asset — an interview's card opening on the interview rather than on the
    programme's first frame. ``edge_start_time`` / ``edge_end_time`` are VERBATIM
    producer values (a number or a ``"00:09:29.219"`` timecode); the client parses them.
    """

    thumbnail: str | None = None
    asset_type: str | None = None
    asset_id: str | None = None
    edge_relationship_id: str | None = None
    edge_relationship_type: str | None = None
    edge_start_time: float | str | None = None
    edge_end_time: float | str | None = None
    #: The link's ``guestStartTime`` and ``parts`` (``[{startTime, endTime}]``, ≤ 16),
    #: verbatim, from the same projection document.
    edge_guest_start_time: float | str | None = None
    edge_parts: tuple[dict[str, Any], ...] | None = None


def _thumbnail_field_by_slug(
    repository: EntityRepository, tenant_id: str, slugs: set[str]
) -> dict[str, str | None]:
    """Map each entity-type slug to its Presentation ``thumbnail_field``.

    One ``list_entity_types`` read per partition (tenant + shared SYSTEM) for
    the WHOLE page — ``get_entity_type_by_slug`` would repeat that linear scan
    per distinct type. Partition precedence (tenant rows win over SYSTEM on a
    slug collision) comes from ``entity_type_partition_order`` — the same
    single rule ``get_entity_type_by_slug`` and the entity indexer use.
    """
    if not slugs:
        return {}
    fields: dict[str, str | None] = {}
    for partition in entity_type_partition_order(tenant_id):
        for row in repository.list_entity_types(partition):
            slug = row.get("entity_type_id")
            if slug in slugs and slug not in fields:
                fields[slug] = row.get("thumbnail_field") or None
    return fields


def _binding_thumbnail(item: dict[str, Any], thumbnail_field: str | None) -> str | None:
    """The explicit key-art value, coerced to a non-empty string or ``None``.

    Two sources, because the two callers pass different shapes. A DynamoDB row carries
    ``metadata`` and the binding is walked live. An entities-index document does NOT
    carry ``metadata`` — indexing every author-defined tenant key would invite a
    dynamic-mapping explosion — so the indexer pre-resolves the same binding into
    ``key_art_thumbnail`` and this reads that.

    Without the pre-resolved arm, arm 1 could never hit in search mode and the same
    entity showed a curator's chosen key art while browsing and the primary asset's
    thumbnail while searching.
    """
    pre_resolved = item.get("key_art_thumbnail")
    if isinstance(pre_resolved, str) and pre_resolved.strip():
        return pre_resolved.strip()
    if not thumbnail_field:
        return None
    value = resolve_binding(item, thumbnail_field)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def resolve_entity_art(
    repository: EntityRepository, tenant_id: str, items: list[dict[str, Any]]
) -> dict[str, EntityArt]:
    """Resolve the display art for a page of entity items.

    ``repository`` is the calling route's own repository instance (shared
    rather than re-instantiated here, so tests exercising a route exercise one
    seam). ``items`` are raw entity rows (DynamoDB items or entities-index
    documents — both carry snake_case attributes). Returns ``entity_id →
    EntityArt`` where a missing key means "no art, render the monogram".
    """
    if not items:
        return {}

    slugs = {str(item.get("entity_type_id") or "") for item in items} - {""}
    field_by_slug = _thumbnail_field_by_slug(repository, tenant_id, slugs)

    art: dict[str, EntityArt] = {}
    primary_by_entity: dict[str, str] = {}
    for item in items:
        entity_id = str(item.get("entity_id") or "")
        if not entity_id:
            continue
        key_art = _binding_thumbnail(item, field_by_slug.get(str(item.get("entity_type_id") or "")))
        if is_map_key_art(key_art):
            # The curator chose the MAP over the primary asset. A hit, so it still
            # short-circuits arm 2 — but it resolves to no thumbnail: the value is not
            # an image path and must never reach an `<img>`. The client recognises the
            # same value on the raw binding and renders its static map (`domain/key_art.py`).
            art[entity_id] = EntityArt()
            continue
        if key_art is not None:
            art[entity_id] = EntityArt(thumbnail=key_art)
            continue
        primary = item.get("primary_asset_id")
        if primary:
            primary_by_entity[entity_id] = str(primary)

    for entity_id, linked in asset_link_art(tenant_id, primary_by_entity).items():
        art[entity_id] = EntityArt(
            thumbnail=linked.get("thumbnail"),
            asset_type=linked.get("asset_type"),
            asset_id=primary_by_entity.get(entity_id),
            edge_relationship_id=linked.get("relationship_id"),
            edge_relationship_type=linked.get("relationship_type"),
            edge_start_time=linked.get("start_time"),
            edge_end_time=linked.get("end_time"),
            edge_guest_start_time=linked.get("guest_start_time"),
            edge_parts=tuple(linked["parts"]) if linked.get("parts") else None,
        )
    return art
