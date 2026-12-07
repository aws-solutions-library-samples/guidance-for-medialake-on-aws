"""Resolve an asset's entity links for denormalisation onto its search documents.

Shared by the asset AND the segment indexer (0), so both media projections
carry the same four fields from the same reading of the entities table:

* ``entity_ids_direct`` / ``entity_types_direct`` — entities the asset links to itself.
* ``entity_names`` / ``entity_names_related`` — the NAMES and aliases of the direct and the
  related entities, so a plain query for a person's name finds
  the media linked to them even when the transcript never spells the name that way.
* ``entity_ids`` / ``entity_types`` — the direct set plus ONE outgoing hop from each
  directly linked entity, over ANY relationship type. This is what filters bind to by
  default: the seeded pipelines hang topics off interviews and organizations off people,
  and no such edge touches an asset, so without the hop ``#topic:…`` could never narrow
  the media rail.

WHY NO TYPE KNOWLEDGE
---------------------
Entity types and relationship types are tenant-defined. An earlier version followed a
hardcoded set of four relationship slugs; a tenant's new relationship type was then never
followed until a code change. The resolver now knows only the graph's shape: outgoing
edges, one hop, entity endpoints. A type a tenant defines tomorrow is covered the moment
the pipeline writes an edge. The judgement "is a person's home town about the programme?"
belongs to the profile, which chooses the depth it filters at (``entities.linkDepth``), and
to the provenance kept here, which makes every inclusion explainable as direct or related.

Bounded on purpose: exactly one hop, outgoing only. Incoming edges are never followed —
another programme's interview that mentions this asset's guest is not about this asset —
and the one-hop bound keeps a hub entity (a topic linked from hundreds of interviews) from
fanning out across the corpus.

WHY THE INDEXERS READ THE ENTITIES TABLE
----------------------------------------
The link is entity-service truth and unreachable from an OpenSearch clause, so "assets
linked to this entity" could only be answered by a graph lookup inside every search's
latency budget. Writing the ids onto the documents turns it into a ``terms`` filter every
retrieval lane already applies. This module reads ``entities-data`` by key only, with
keys from ``shared_utilities.entity_keys`` (the one definition the entity service uses):

* ``PK = TENANT#{t}#ASSET#{asset}``, ``SK = REL#{relationship_id}`` — the asset's copy of
  each asset-to-entity link, carrying ``target_id`` / ``target_type``.
* ``PK = TENANT#{t}#ENTITY#{entity}``, ``SK = REL#{relationship_id}`` — the entity's copy
  of each link, with ``direction`` (``outgoing``/``incoming``/``self``) and both ends.
* ``PK = TENANT#{t}#ENTITY#{entity}``, ``SK = CORE`` — the entity, carrying
  ``entity_type_id``.

A link whose target entity row is MISSING is kept by id with an empty type: the edge is
still truth, and dropping it would make the asset silently unfindable by an entity the
operator can still see on it. A link to a SOFT-DELETED entity (``status = deleted``, the
service's delete) or one being purged (``status = purging``) is dropped: the operator
removed it, and the ``EntityDeleted`` event is what reindexes the asset so it stops
narrowing media. (The link itself stays, and the entity read plane shows it as "In trash";
that is the relationship projection's job, not this resolver's.)

MERGE REDIRECTS
---------------
A merged entity points at its survivor with ``merged_into``, and a survivor can itself be
merged later, so the redirect is a CHAIN. :func:`follow_redirects` is the one rule, shared in
meaning with the entity service's ``EntityRepository.resolve_survivor``:
at most :data:`MAX_REDIRECT_DEPTH` (8) hops, a per-request cache, and **cycle-safe**:
a loop (``A -> B -> A``, which a correct write path never produces but a repaired or
hand-edited table could) stops at the last entity before it would repeat, rather than
spinning to the cap and landing on whichever node the cap happens to fall on. A chain longer
than the cap stops at the entity the cap reached. Neither case raises: a bad redirect must
degrade one asset's related ids, not fail its indexing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key

from shared_utilities import entity_keys as ek
from shared_utilities.entity_redirects import MAX_REDIRECT_DEPTH, follow_redirects

logger = Logger(child=True)
#: The one endpoint kind that is NOT an entity. The service writes an entity endpoint's
#: `target_type` as its TYPE SLUG (`person`, `location`, …), never the literal "entity",
#: so the test is exclusion — anything that is not an asset is an entity.
_ASSET_ENDPOINT_KIND = "asset"
#: `DELETE /entities/{id}` is a SOFT delete: the row stays with this status and its edges
#: stay too. An operator removed the entity, so it must stop narrowing media — unlike a row
#: that is simply missing, which is kept by id (see the module docstring).
_DELETED_STATUS = "deleted"
#: A purge in progress is the same to this resolver as Trash: the entity must not narrow media.
_GONE_STATUSES = frozenset({_DELETED_STATUS, "purging"})

_table: Any = None


def _entities_table() -> Any | None:
    """The entities table, or ``None`` when the indexer is not wired to one.

    ``None`` rather than raising: an indexer deployed without the variable must keep
    indexing — with no entity links — instead of failing every document over an optional
    enrichment.
    """
    global _table  # noqa: PLW0603 - module-level client cache, the Lambda idiom
    name = os.environ.get(ek.DATA_TABLE_ENV, "")
    if not name:
        return None
    if _table is None:
        _table = boto3.resource("dynamodb").Table(name)
    return _table


def _links_in(table: Any, pk: str) -> list[dict]:
    """Every link copy in one partition (entity or asset)."""
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(ek.REL),
        "ProjectionExpression": "source_id, source_type, target_id, target_type, direction",
    }
    items: list[dict] = []
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


def _outgoing_entity_targets(table: Any, pk: str) -> list[str]:
    """Ids of the entities the partition's owner links to, in one bounded query."""
    return [
        str(item["target_id"])
        for item in _links_in(table, pk)
        if item.get("target_id")
        and str(item.get("direction") or "outgoing") in ("outgoing", "self")
        and str(item.get("target_type") or "") != _ASSET_ENDPOINT_KIND
    ]


def _entity_rows(table: Any, tenant_id: str, entity_ids: list[str]) -> dict[str, dict]:
    """``{entity_id: {"entity_type_id", "merged_into"}}`` for every id that still has a row."""
    rows: dict[str, dict] = {}
    # BatchGetItem takes at most 100 keys per call.
    for start in range(0, len(entity_ids), 100):
        chunk = entity_ids[start : start + 100]
        response = table.meta.client.batch_get_item(
            RequestItems={
                table.name: {
                    "Keys": [{"PK": ek.entity_pk(tenant_id, eid), "SK": ek.CORE} for eid in chunk],
                    "ProjectionExpression": "PK, entity_type_id, merged_into, #s, #n, aliases",
                    "ExpressionAttributeNames": {"#s": "status", "#n": "name"},
                }
            }
        )
        for item in response.get("Responses", {}).get(table.name, []):
            eid = ek.entity_id_from_pk(str(item.get("PK", ""))) or ""
            rows[eid] = {
                "entity_type_id": str(item.get("entity_type_id") or ""),
                "merged_into": str(item.get("merged_into") or ""),
                "deleted": str(item.get("status") or "") in _GONE_STATUSES,
                "names": _names_of(item),
            }
    return rows


def _names_of(item: dict) -> tuple[str, ...]:
    """The entity's name then its aliases, stripped, de-duplicated, order preserved."""
    raw = [item.get("name"), *(item.get("aliases") or [])]
    out: list[str] = []
    for value in raw:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


@dataclass(frozen=True)
class EntityLinks:
    """An asset's resolved entity links, with provenance.

    ``direct`` is the asset's own links; ``related`` is one outgoing hop beyond them, with
    the direct entity each came through. Both are sorted and de-duplicated so two reads of
    the same graph yield byte-identical documents. ``related`` never repeats a direct id.
    """

    direct: tuple[tuple[str, str], ...] = ()
    #: ``(entity_id, entity_type_id, via_entity_id)``
    related: tuple[tuple[str, str, str], ...] = field(default=())
    #: ``(entity_id, (name, *aliases))`` for every entity above that still has a row.
    names: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())

    @property
    def all_ids(self) -> list[str]:
        return sorted({eid for eid, _ in self.direct} | {eid for eid, _, _ in self.related})

    @property
    def direct_ids(self) -> list[str]:
        return [eid for eid, _ in self.direct]

    @property
    def all_types(self) -> list[str]:
        return sorted({t for _, t in self.direct if t} | {t for _, t, _ in self.related if t})

    @property
    def direct_types(self) -> list[str]:
        return sorted({t for _, t in self.direct if t})

    def _names_for(self, ids: list[str]) -> list[str]:
        by_id = dict(self.names)
        out: list[str] = []
        for eid in ids:
            for name in by_id.get(eid, ()):
                if name not in out:
                    out.append(name)
        return out

    @property
    def direct_names(self) -> list[str]:
        return self._names_for(self.direct_ids)

    @property
    def related_names(self) -> list[str]:
        """Names of related entities that are not also a direct entity's name."""
        direct = set(self.direct_names)
        return [n for n in self._names_for([eid for eid, _, _ in self.related]) if n not in direct]

    def document_fields(self) -> dict[str, list[str]]:
        """The denormalised fields, under the names both media mappings declare."""
        return {
            "entity_ids": self.all_ids,
            "entity_ids_direct": self.direct_ids,
            "entity_types": self.all_types,
            "entity_types_direct": self.direct_types,
            "entity_names": self.direct_names,
            "entity_names_related": self.related_names,
        }


EMPTY_LINKS = EntityLinks()


def entity_links_for_asset(tenant_id: str, asset_id: str) -> EntityLinks:
    """Resolve the asset's direct links and one outgoing hop beyond them.

    Bounded queries only: one prefix query for the asset's links, one per directly linked
    entity for the hop, one batch read for every type. Empty when the table is not
    configured or the asset has no links.
    """
    table = _entities_table()
    if table is None:
        return EMPTY_LINKS

    direct_ids = sorted(set(_outgoing_entity_targets(table, ek.asset_pk(tenant_id, asset_id))))
    if not direct_ids:
        return EMPTY_LINKS

    via: dict[str, str] = {}
    for source in direct_ids:
        for target in _outgoing_entity_targets(table, ek.entity_pk(tenant_id, source)):
            if target in direct_ids or target == asset_id:
                continue
            # Keep the first (lowest) direct entity as provenance when several reach it.
            via.setdefault(target, source)

    rows = _entity_rows(table, tenant_id, sorted(set(direct_ids) | set(via)))
    # Soft-deleted endpoints drop out — direct ones, and related ones whether the deleted
    # entity is the target or the intermediate it was reached through.
    deleted = {eid for eid, row in rows.items() if row["deleted"]}
    if deleted:
        direct_ids = [eid for eid in direct_ids if eid not in deleted]
        via = {t: v for t, v in via.items() if t not in deleted and v not in deleted}
        if not direct_ids:
            return EMPTY_LINKS
    # A MERGED entity keeps its edges (merge is a lifecycle mark, not a rewire), so the
    # asset stays findable by the merged id AND becomes findable by the survivor: the
    # survivor rides as a related link via the merged entity. The survivor is found by
    # following the whole redirect chain (A into B, B into C), capped and cycle-safe.
    redirect_cache: dict[str, str] = {}

    probed: set[str] = set(rows)

    def merged_into(eid: str) -> str:
        if eid not in probed:
            probed.add(eid)
            rows.update(_entity_rows(table, tenant_id, [eid]))
        return rows.get(eid, {}).get("merged_into", "")

    survivors: dict[str, str] = {}
    for eid in sorted(set(direct_ids) | set(via)):
        if not merged_into(eid):
            continue
        survivor = follow_redirects(eid, merged_into, cache=redirect_cache)
        if survivor != eid and survivor not in direct_ids:
            survivors[eid] = survivor
    for eid, survivor in survivors.items():
        via.setdefault(survivor, via.get(eid, eid))
    # A survivor that is itself in Trash or being purged does not narrow media either.
    for survivor in set(survivors.values()):
        merged_into(survivor)  # make sure its row is loaded
        if rows.get(survivor, {}).get("deleted"):
            via.pop(survivor, None)

    def type_of(eid: str) -> str:
        return rows.get(eid, {}).get("entity_type_id", "")

    links = EntityLinks(
        direct=tuple((eid, type_of(eid)) for eid in direct_ids),
        related=tuple((eid, type_of(eid), via[eid]) for eid in sorted(via)),
        names=tuple(
            (eid, rows[eid].get("names", ()))
            for eid in sorted(set(direct_ids) | set(via))
            if eid in rows and rows[eid].get("names")
        ),
    )
    logger.debug(
        "Resolved entity links for asset",
        extra={"asset_id": asset_id, "direct": len(links.direct), "related": len(links.related)},
    )
    return links


def assets_linked_to_entity(tenant_id: str, entity_id: str, *, depth: int = 2) -> list[str]:
    """The assets whose documents mention ``entity_id`` — the freshness fan-out.

    Read through the entity's incoming link copies: the assets that link to it directly,
    then (``depth=2``) the assets that link to any entity that links to it, because those
    documents carry it as a related id. Two bounded hops at most, mirroring the forward
    resolver's one-hop bound. Order-insensitive and de-duplicated.
    """
    table = _entities_table()
    if table is None:
        return []

    def incoming(target: str) -> list[tuple[str, str]]:
        return [
            (str(i["source_id"]), str(i.get("source_type") or ""))
            for i in _links_in(table, ek.entity_pk(tenant_id, target))
            if i.get("source_id") and str(i.get("direction") or "") == "incoming"
        ]

    assets: set[str] = set()
    frontier = [entity_id]
    for _ in range(max(1, depth)):
        next_frontier: list[str] = []
        for target in frontier:
            for source_id, source_type in incoming(target):
                if source_type == _ASSET_ENDPOINT_KIND:
                    assets.add(source_id)
                else:
                    next_frontier.append(source_id)
        frontier = next_frontier
        if not frontier:
            break
    return sorted(assets)


__all__ = [
    "EMPTY_LINKS",
    "MAX_REDIRECT_DEPTH",
    "EntityLinks",
    "assets_linked_to_entity",
    "entity_links_for_asset",
    "follow_redirects",
]
