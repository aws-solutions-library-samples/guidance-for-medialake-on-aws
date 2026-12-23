"""Business logic for the read-plane projector.

Routes the consumed event families into the tenant's relationship documents (kind
``relationship`` in ``entities_{t}``; an asset-sourced link is a ``source_type: asset``
edge):

- ``RelationshipCreated`` / ``AssetRelationshipCreated`` / ``RelationshipUpdated`` → read
  the forward ``REL#`` row + endpoint truth (the asset snapshot from the assets API) →
  index the relationship document.
- ``RelationshipDeleted`` → delete the document (404-safe).
- ``EntityUpdated`` / ``EntityMetadataUpdated`` → rebuild the entity's display
  sub-doc → one ``update_by_query`` per side.
- ``EntityDeleted`` / ``EntityMerged`` → tombstone the endpoint's display
  sub-docs, RETAINING the snapshot. Relationship documents are never
  deleted on entity delete — the edge is system-of-record truth.
- ``BlockVersionPublished``, scope=entity → re-resolve presentation bindings and
  re-display every entity of that type (bounded: distinct ids via composite agg, paged).
  scope=asset → refresh the predicate-field set (cold-path capabilities read) and
  re-project the snapshot of every linked asset. Normalised by ``domain.schema_events``.
- ``BlockSettingsUpdated``, scope=asset → refresh the predicate-field set (an index flag turned
  on in place can add a filterable asset field).
- ``ContentIndexReconciled`` with ``trigger=platform-publish`` (the indexes domain, one per
  tenant and family, after a block published under the reserved platform tenant has been
  mapped into the tenant's index): family ``assets`` → refresh that tenant's asset
  predicates, family ``entities`` → re-display every entity of each of the tenant's types.
  This is the only signal a tenant gets after a ``SYSTEM`` block publish, because the publish
  event itself names the reserved partition and is skipped here. Every other trigger is
  ignored: the event is also emitted by the periodic sweep for every tenant, and a tenant's own
  publish already reaches this worker directly.
- Assets family (what the assets domain actually emits):
  ``AssetMetadataUpdated`` / ``AssetReclassified`` / ``AssetRestoredFromTrash`` /
  ``RepresentationRegistered`` → fetch the asset's snapshot from the assets API →
  refresh ``source_display``, ``predicates`` and ``source_search_text`` on the edges it
  sources (restore additionally re-fills cleared ``primary_asset_id`` slots on linked
  entities); ``AssetMovedToTrash`` / ``AssetPermanentlyDeleted`` → tombstone the asset's
  display snapshot AND re-point ``primary_asset_id`` on entities whose primary it was
  (the trash/purge leg of the lifecycle in ``domain/primary_asset`` — the unlink leg
  lives in the API route, but deletion is an assets-domain act and these events are the
  only place this domain learns of it).

Rebuild: the handler's direct-invoke branch calls :func:`rebuild` with
``{"tenant_id": ...}`` — pages the tenant partition's forward ``REL#`` rows,
re-projects every edge, then sweeps stale documents (whose ``REL#`` row is gone) via
``projected_at``.

Residual (EntityMerged): DynamoDB ``REL#`` rows are not rewired onto the
canonical entity on merge today; the projection mirrors the store, so the
merged endpoint is tombstoned rather than repointed.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain import read_plane
from domain.activity import ActivityContext
from domain.events import PROJECTION_GONE, PROJECTION_TRASHED, projection_state
from domain.primary_asset import linked_asset_ids, promotion_candidates
from domain.relationships import ASSET_ENDPOINT_KIND
from domain.schema_events import (
    PRESENTATION_DETAIL_TYPES,
    PUBLISH_DETAIL_TYPES,
    SETTINGS_DETAIL_TYPES,
    normalise_publish_detail,
)
from infra.repositories import EntityRepository, _sortable_stamp, entity_type_partition_order

from shared_utilities import EventTypes
from shared_utilities.reserved_tenants import is_reserved_tenant_id
from shared_utilities.time_utils import utc_iso

try:
    import assets_gateway  # Lambda runtime: the worker directory is the import root
    import capabilities_gateway
    import search_gateway
except ModuleNotFoundError:  # tests import as a package (backend/src/entities on path)
    from workers.project_read_plane import assets_gateway, capabilities_gateway, search_gateway

logger = Logger()

_repository = EntityRepository()


def _skips_platform_partition(tenant_id: str, sweep: str) -> bool:
    """Whether a publish names the reserved platform partition, which has no read plane.

    The catalog seeder announces the shipped blocks under ``SYSTEM``. No relationship
    document is ever written for a reserved partition, so there is nothing to re-display,
    and the content-index search refuses it as a tenant: without this check every seeded
    block fails three deliveries and lands on the DLQ. This worker does not fan a platform
    publish out. A tenant picks up a platform block's bindings from the
    ``ContentIndexReconciled`` the indexes domain emits for it once its own index is mapped
    (see :func:`_refresh_after_reconcile`).
    """
    if not is_reserved_tenant_id(tenant_id):
        return False
    logger.info(
        "Skipped read-plane sweep for a platform-partition publish",
        extra={"tenant_id": tenant_id, "sweep": sweep},
    )
    return True


def _system_ctx() -> ActivityContext:
    """Primary-asset upkeep is this worker acting on its own authority."""
    return ActivityContext.system("entities-read-plane")


#: Events whose consequence is a re-resolved display sub-doc for one entity.
#: ``EntityMetadataUpdated`` and ``MetadataAliasUpdated`` both carry the
#: entity id as ``resource_id`` (contracts/events/entity-metadata-updated /
#: metadata-alias-updated schemas); an alias move (promote/rollback) changes
#: the entity row's production ``metadata`` mirror, so bindings must
#: re-resolve.
_ENTITY_DISPLAY_EVENTS = frozenset(
    {"EntityUpdated", "EntityMetadataUpdated", "MetadataAliasUpdated"}
)
_ASSET_REFRESH_EVENTS = frozenset(
    {
        "AssetMetadataUpdated",
        "AssetReclassified",
        "AssetRestoredFromTrash",
        # A pipeline registering a representation is how a thumbnail/proxy comes
        # into existence AFTER the asset was linked. Without this, an asset
        # linked before its thumbnail was generated kept a null
        # ``source_display.thumbnail`` snapshot forever — visible as a permanently
        # blank Related Assets row and a permanently monogrammed entity card.
        "RepresentationRegistered",
    }
)
_ASSET_TOMBSTONE_EVENTS = frozenset({"AssetMovedToTrash", "AssetPermanentlyDeleted"})

#: Relationship-document sides carrying an embedded display sub-doc.
_SIDES = ("source", "target")


# ---------------------------------------------------------------------------
# Display resolution
# ---------------------------------------------------------------------------


def _type_row(
    tenant_id: str, slug: str, cache: dict[str, dict | None] | None = None
) -> dict | None:
    """ENTITYTYPE# catalog row for a type slug (per-call memoised via ``cache``)."""
    if not slug:
        return None
    if cache is not None and slug in cache:
        return cache[slug]
    row = _repository.get_entity_type_by_slug(tenant_id, slug)
    if cache is not None:
        cache[slug] = row
    return row


#: The counterpart's lifecycle as a link shows it. ``trashed`` renders
#: "In trash"; ``gone`` is a purged or purging endpoint. Kept beside ``tombstone`` (which
#: both set) so a reader that only knows the boolean still hides the card.
LINK_ENDPOINT_ACTIVE = "active"
LINK_ENDPOINT_TRASHED = "trashed"
LINK_ENDPOINT_GONE = "gone"


def endpoint_status(item: dict | None) -> str:
    """The link-endpoint status of an entity row (``None`` for a missing one)."""
    state = projection_state(item)
    if state == PROJECTION_GONE:
        return LINK_ENDPOINT_GONE
    if state == PROJECTION_TRASHED:
        return LINK_ENDPOINT_TRASHED
    return LINK_ENDPOINT_ACTIVE


def _display_with_status(display: dict[str, Any], item: dict | None) -> dict[str, Any]:
    """Stamp the endpoint status onto a display sub-doc, and tombstone a purging one."""
    status = endpoint_status(item)
    return {
        **display,
        "status": status,
        "tombstone": display.get("tombstone") or status != "active",
    }


def _entity_display(
    tenant_id: str,
    entity_id: str,
    fallback_type: str = "",
    cache: dict[str, dict | None] | None = None,
) -> dict[str, Any]:
    """Resolve one endpoint's display sub-doc from the authoritative item.

    A missing item projects a tombstone row (the event outran the read,
    or the endpoint was deleted); the edge document still carries the type
    known from the relationship row. The sub-doc also carries ``status``
    (``active`` | ``trashed`` | ``gone``) so a link to Trash reads "In trash" rather
    than looking like a purged endpoint.
    """
    item = _repository.get(tenant_id, entity_id)
    slug = (item or {}).get("entity_type_id") or fallback_type
    return _display_with_status(
        read_plane.build_entity_display(
            item, _type_row(tenant_id, slug, cache), entity_type_id=slug
        ),
        item,
    )


def _predicate_fields(tenant_id: str) -> list[str]:
    """The tenant's asset predicate-field set: ASSETPRED# row, else the default.

    Row-absent and fields-empty are distinct: an EXISTING row is authoritative
    verbatim — even ``fields: []`` (capabilities said nothing is filterable).
    The platform default applies only when NO row exists.
    """
    row = _repository.get_asset_predicate_fields(tenant_id)
    if row is not None:
        return [str(f) for f in row.get("fields") or []]
    return list(read_plane.DEFAULT_ASSET_PREDICATE_FIELDS)


# ---------------------------------------------------------------------------
# Projection builders (used by both the event path and the rebuild)
# ---------------------------------------------------------------------------


#: An asset's lifecycle status, mapped onto the link-endpoint vocabulary entity endpoints use.
_ASSET_ENDPOINT_STATUS = {"trashed": "trashed", "purging": "gone", "deleted": "gone"}


def _asset_snapshot(
    tenant_id: str, asset_id: str, fields: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(display, predicates)`` of one asset from the assets API.

    A missing asset is a tombstone display with no predicates; any other failure raises
    so the message is retried rather than projected with a stale snapshot.
    """
    snapshot = assets_gateway.fetch_link_snapshot(tenant_id, asset_id, fields)
    if snapshot is None:
        return assets_gateway.tombstone_display(), {}
    display = dict(snapshot["display"])
    status = _ASSET_ENDPOINT_STATUS.get(str(display.get("status") or ""), "active")
    display["status"] = status
    display["tombstone"] = bool(display.get("tombstone")) or status != "active"
    return display, dict(snapshot["predicates"])


def _project_forward_row(
    tenant_id: str,
    forward: dict[str, Any],
    *,
    type_cache: dict[str, dict | None] | None = None,
    predicate_fields: list[str] | None = None,
) -> str:
    """Project one forward (SoR) row. Returns ``asset_link`` or ``relationship``.

    Every projected document — event path and rebuild alike — is stamped
    ``projected_at`` = now: the rebuild's stale-doc sweep keys on it.
    """
    projected_at = utc_iso()
    if forward.get("source_type") == ASSET_ENDPOINT_KIND:
        asset_id = str(forward.get("source_id") or "")
        fields = predicate_fields if predicate_fields is not None else _predicate_fields(tenant_id)
        source_display, predicates = _asset_snapshot(tenant_id, asset_id, fields)
        target_display = _entity_display(
            tenant_id, forward.get("target_id", ""), forward.get("target_type", ""), type_cache
        )
        search_gateway.index_relationship(
            read_plane.build_relationship_doc(
                forward,
                source_display,
                target_display,
                projected_at=projected_at,
                predicates=predicates,
            )
        )
        return "asset_link"

    source_display = _entity_display(
        tenant_id, forward.get("source_id", ""), forward.get("source_type", ""), type_cache
    )
    target_display = _entity_display(
        tenant_id, forward.get("target_id", ""), forward.get("target_type", ""), type_cache
    )
    search_gateway.index_relationship(
        read_plane.build_relationship_doc(
            forward, source_display, target_display, projected_at=projected_at
        )
    )
    return "relationship"


def _project_link(
    tenant_id: str,
    source_id: str,
    relationship_id: str,
    type_cache: dict[str, dict | None] | None = None,
    *,
    source_is_asset: bool = False,
) -> None:
    """Read the source's copy of the link and project it; a missing row is a skip."""
    forward = (
        _repository.get_asset_relationship(tenant_id, source_id, relationship_id)
        if source_is_asset
        else _repository.get_relationship(tenant_id, source_id, relationship_id)
    )
    if forward is None:
        logger.warning(
            "Forward relationship row not found — skipping (deleted or event outran the write)",
            extra={
                "tenant_id": tenant_id,
                "source_id": source_id,
                "relationship_id": relationship_id,
            },
        )
        return
    _project_forward_row(tenant_id, forward, type_cache=type_cache)


# ---------------------------------------------------------------------------
# Entity display refresh / tombstones
# ---------------------------------------------------------------------------


def _refresh_entity_display(
    tenant_id: str, entity_id: str, type_cache: dict[str, dict | None] | None = None
) -> None:
    """Rebuild an entity's display sub-doc on both sides of every edge it is on."""
    item = _repository.get(tenant_id, entity_id)
    if item is None:
        # Deleted between the event and this read — tombstone, retain snapshot.
        _tombstone_entity(tenant_id, entity_id)
        return
    slug = item.get("entity_type_id") or ""
    display = _display_with_status(
        read_plane.build_entity_display(
            item, _type_row(tenant_id, slug, type_cache), entity_type_id=slug
        ),
        item,
    )
    # Every edge carries both endpoints' displays, asset-sourced ones included, so one
    # update per side covers them all.
    for side in _SIDES:
        search_gateway.update_endpoint_display(tenant_id, entity_id, side, display)


def _tombstone_entity(tenant_id: str, entity_id: str) -> None:
    """Tombstone the entity's display on both sides — snapshot retained.

    Trash keeps its snapshot and reads "In trash"; the status is therefore recomputed
    from the row, so a purging or absent entity reads ``gone`` and a trashed one
    ``trashed``.
    """
    status = endpoint_status(_repository.get(tenant_id, entity_id, with_metadata=False))
    for side in _SIDES:
        search_gateway.tombstone_endpoint(tenant_id, entity_id, side, status=status)


# ---------------------------------------------------------------------------
# SchemaVersionPublished handling
# ---------------------------------------------------------------------------

#: The presentation keys a display sub-doc is BUILT from. Only these gate the
#: per-entity sweep on a presentation PATCH — everything else in the block
#: (icon, colour, plural label, card columns) is read from the type catalog at
#: render time and needs no per-entity work.
_DISPLAY_ROLE_KEYS = ("title_field", "subtitle_field", "thumbnail_field", "geo_field")


def _display_roles_changed(detail: dict[str, Any]) -> bool:
    """Whether a presentation update moved any of the three display roles.

    Event-internal by design: ``previous_presentation`` rides
    ``BlockPresentationUpdated`` precisely so this diff never reads the stored
    ``ENTITYTYPE#`` row — the catalog worker consumes the same event on another
    queue and may have already replaced that row, and a row-based diff would
    then see no change and skip a sweep the edit actually required.

    Fails OPEN: an event missing ``previous_presentation`` (a malformed or
    future-shaped detail) reports ``True``, because a redundant sweep is
    recoverable and a silently stale display is not.
    """
    current = detail.get("presentation")
    previous = detail.get("previous_presentation")
    if not isinstance(current, dict) or not isinstance(previous, dict):
        return True
    return any(
        (current.get(key) or None) != (previous.get(key) or None) for key in _DISPLAY_ROLE_KEYS
    )


def _schema_id_of(detail: dict[str, Any]) -> str:
    """V1 names it ``schema_id``, V2 ``block_id``; the catalog row is keyed by whichever."""
    return str(detail.get("schema_id") or detail.get("block_id") or "")


def _display_sweep_is_superseded(tenant_id: str, detail: dict[str, Any]) -> bool:
    """Whether a newer presentation has already been swept for this type.

    The sweep binds from the event's OWN presentation (see :func:`_refresh_type_display`),
    which is what keeps it clear of the cross-queue race with ``project_schema_types`` — and
    also what left it blind to redelivery: an older event re-applied its old
    title/subtitle/thumbnail to every entity of the type, and they stayed that way until the
    next presentation event or publish.

    The watermark is this worker's OWN (``display_swept_at``), not the catalog consumer's
    ``source_updated_at``. Reading the other consumer's stamp looked cheaper and needed no
    new state, but it only rejects a stale event once that worker has already advanced —
    two queues, so if the read plane sees the newer event first and the catalog is still
    behind, the older event passes and sweeps anyway. A watermark this worker advances
    itself does not depend on another consumer's progress.

    **Residual, stated rather than implied.** This orders whole sweeps, not the per-entity
    writes inside one. Two deliveries can both pass this gate and interleave, and the
    display doc each entity ends on is then decided by which write lands last. Closing that
    needs the same conditional write at the per-entity display level, which is a change to
    every display writer rather than a guard here.

    No stamp on the event, or no watermark yet, means there is nothing to order against and
    the sweep proceeds — the pre-existing behaviour, and the safe direction.
    """
    incoming = _sortable_stamp(str(detail.get("updated_at") or ""))
    schema_id = _schema_id_of(detail)
    if incoming is None or not schema_id:
        return False
    stored = _sortable_stamp(str(_repository.display_sweep_watermark(tenant_id, schema_id) or ""))
    return stored is not None and stored > incoming


def _refresh_type_display(tenant_id: str, detail: dict[str, Any]) -> None:
    """scope=entity publish — presentation bindings may have changed.

    Bindings come from the event's own presentation block when present (fresh,
    and immune to cross-queue ordering against ``project_schema_types``),
    falling back to the persisted ENTITYTYPE# row. Display VALUES need
    per-entity re-reads, bounded by paging distinct entity ids of the type
    from the relationship documents (composite agg).

    Guarded here rather than at the two call sites so the publish path and the presentation
    path cannot drift apart on which events count — the same reasoning that keeps the status
    gate identical in both consumers of these events.
    """
    if _skips_platform_partition(tenant_id, "entity-display"):
        return
    slug = detail.get("name") or ""
    if not slug:
        logger.warning(
            "SchemaVersionPublished (entity) missing name; cannot re-display",
            extra={"tenant_id": tenant_id, "schema_id": detail.get("schema_id")},
        )
        return
    if _display_sweep_is_superseded(tenant_id, detail):
        logger.info(
            "Skipped superseded display sweep; a newer presentation is already swept",
            extra={
                "tenant_id": tenant_id,
                "entity_type_id": slug,
                "updated_at": detail.get("updated_at"),
            },
        )
        return
    presentation = detail.get("presentation")
    type_row = (
        {
            "title_field": presentation.get("title_field"),
            "subtitle_field": presentation.get("subtitle_field"),
            "thumbnail_field": presentation.get("thumbnail_field"),
            "geo_field": presentation.get("geo_field"),
        }
        if isinstance(presentation, dict)
        else _type_row(tenant_id, slug)
    )
    refreshed = 0
    for side in _SIDES:
        for entity_id in search_gateway.iter_distinct_ids(
            tenant_id,
            f"{side}_id",
            {"term": {f"{side}_type": slug}},
        ):
            item = _repository.get(tenant_id, entity_id)
            display = _display_with_status(
                read_plane.build_entity_display(item, type_row, entity_type_id=slug), item
            )
            search_gateway.update_endpoint_display(tenant_id, entity_id, side, display)
            refreshed += 1
    # AFTER the sweep, so a failure part-way leaves the watermark where it was and the SQS
    # retry re-sweeps. Advancing first would make a crashed sweep unrepeatable.
    stamp = str(detail.get("updated_at") or "")
    schema_id = _schema_id_of(detail)
    if stamp and schema_id:
        _repository.advance_display_sweep_watermark(tenant_id, schema_id, stamp)
    logger.info(
        "Re-displayed entities of type after schema publish",
        extra={"tenant_id": tenant_id, "entity_type_id": slug, "refreshed": refreshed},
    )


#: The reconcile families this worker acts on, and the ``state`` that means the index is mapped.
_RECONCILE_ASSETS = "assets"
_RECONCILE_ENTITIES = "entities"
_RECONCILE_ACTIVE = "active"
#: The only ``ContentIndexReconciled.trigger`` that needs a sweep here.
_RECONCILE_PLATFORM_PUBLISH = "platform-publish"


def _refresh_after_reconcile(tenant_id: str, detail: dict[str, Any]) -> None:
    """A tenant's index was reconciled: run the sweep its family's documents depend on.

    ``assets`` re-reads the tenant's filterable asset fields (the ``ASSETPRED#`` row) and
    re-projects every linked asset. ``entities`` re-displays the entities of every type the
    tenant resolves, its own and the shared platform ones. Other families (``vectors``) hold
    nothing this worker projects, and a run whose state is not ``active`` mapped nothing, so
    both are ignored, as is any run whose ``trigger`` is not ``platform-publish`` (a sweep
    tick, a tenant's own publish, a lifecycle event, or an event that names none).

    **No ordering stamp, on purpose.** The event names no type and carries no timestamp, so
    these display sweeps run unordered: they bind from the catalog row as it is now, which is
    current truth, and they never advance the per-type watermark. The watermark only orders
    sweeps that carry a presentation of their own (a publish or a presentation PATCH), and a
    reconcile arriving after a newer presentation sweep must not be skipped as "superseded":
    it re-applies the same current bindings.
    """
    family = str(detail.get("family") or "")
    if detail.get("trigger") != _RECONCILE_PLATFORM_PUBLISH:
        logger.debug(
            "Ignored reconcile that does not follow a platform publish",
            extra={"tenant_id": tenant_id, "family": family, "trigger": detail.get("trigger")},
        )
        return
    if family not in (_RECONCILE_ASSETS, _RECONCILE_ENTITIES):
        logger.debug("Ignoring reconcile of another family", extra={"family": family})
        return
    if detail.get("state") != _RECONCILE_ACTIVE:
        logger.info(
            "Ignored reconcile that did not map the index",
            extra={"tenant_id": tenant_id, "family": family, "state": detail.get("state")},
        )
        return
    if family == _RECONCILE_ASSETS:
        _refresh_asset_predicates(tenant_id)
        return
    seen: set[str] = set()
    for partition in entity_type_partition_order(tenant_id):
        for row in _repository.list_entity_types(partition):
            slug = str(row.get("entity_type_id") or "")
            if not slug or slug in seen:
                continue
            seen.add(slug)  # the tenant's own row shadows a platform type of the same slug
            _refresh_type_display(tenant_id, {"name": slug, "presentation": dict(row)})


def _refresh_asset_predicates(tenant_id: str) -> None:
    """scope=asset publish — refresh the predicate-field SET + re-project links.

    One cold-path authoritative capabilities read. On unavailability
    the existing ASSETPRED# row is kept; if none exists, the seeder-derived
    platform default is pinned. Then every linked asset's snapshot (display and
    ``predicates``) is fetched from the assets API and re-projected.
    """
    if _skips_platform_partition(tenant_id, "asset-predicates"):
        return
    document = capabilities_gateway.fetch_capabilities_document(tenant_id)
    if document is not None:
        fields = read_plane.extract_filterable_asset_fields(document)
        _repository.upsert_asset_predicate_fields(tenant_id, fields=fields, source="capabilities")
    else:
        existing = _repository.get_asset_predicate_fields(tenant_id)
        if existing is None:
            fields = list(read_plane.DEFAULT_ASSET_PREDICATE_FIELDS)
            _repository.upsert_asset_predicate_fields(tenant_id, fields=fields, source="default")
        else:
            fields = [str(f) for f in existing.get("fields") or []]

    refreshed = 0
    for asset_id in _linked_assets(tenant_id):
        display, predicates = _asset_snapshot(tenant_id, asset_id, fields)
        search_gateway.update_asset_source(tenant_id, asset_id, display, predicates)
        refreshed += 1
    logger.info(
        "Refreshed asset predicate set + link documents",
        extra={"tenant_id": tenant_id, "fields": fields, "assets_refreshed": refreshed},
    )


# ---------------------------------------------------------------------------
# Asset display refresh / tombstones
# ---------------------------------------------------------------------------


def _linked_assets(tenant_id: str):
    """Yield the ids of assets that are the source of at least one edge."""
    return search_gateway.iter_distinct_ids(
        tenant_id, "source_id", {"term": {"source_type": ASSET_ENDPOINT_KIND}}
    )


def _refresh_asset(tenant_id: str, asset_id: str) -> None:
    """Fetch the asset's snapshot from the assets API and refresh the edges it sources."""
    display, predicates = _asset_snapshot(tenant_id, asset_id, _predicate_fields(tenant_id))
    search_gateway.update_asset_source(tenant_id, asset_id, display, predicates)


# ---------------------------------------------------------------------------
# Primary-asset lifecycle (the trash/purge/restore leg — see domain/primary_asset)
# ---------------------------------------------------------------------------


def _asset_is_live(tenant_id: str, asset_id: str) -> bool:
    """Whether the asset still exists and is not trashed.

    Asks the assets API: a purged asset answers 404 and a trashed or purging one is a
    tombstone. A fabricated id that never resolved to an asset reads as dead too, which
    is exactly right: it must never be promoted.
    """
    snapshot = assets_gateway.fetch_link_snapshot(tenant_id, asset_id, [])
    return snapshot is not None and not snapshot["display"].get("tombstone")


def _entities_linked_to_asset(tenant_id: str, asset_id: str):
    """Yield the ids of entities holding a link to the asset (projection query)."""
    return search_gateway.iter_distinct_ids(
        tenant_id,
        "target_id",
        {"term": {"source_type": ASSET_ENDPOINT_KIND}},
        {"term": {"source_id": asset_id}},
    )


def _repoint_primaries_off_asset(tenant_id: str, asset_id: str) -> None:
    """Re-point every entity whose primary is the just-tombstoned asset.

    This is the trash/purge leg of the primary-asset lifecycle. The unlink leg
    lives in the API route (``routes/relationships.py``) because unlinking is
    an entities-domain request; asset deletion happens in the ASSETS domain,
    so the only place the entities domain learns of it is here, consuming the
    trash/purge events. Without this leg, an entity whose primary was deleted
    kept pointing at it forever and rendered a monogram even with other live
    linked images.

    Selection: the oldest remaining LIVE candidate
    (``domain.primary_asset.promotion_candidates`` + :func:`_asset_is_live`),
    excluding the tombstoned asset itself, which is excluded explicitly rather than
    trusted to read dead. The repository write is conditional on the primary still naming the
    tombstoned asset, so a concurrent explicit ``PUT`` is never undone.

    Per-entity failures are collected and re-raised at the end: unlike the API
    hooks there is no user request to protect, so failing the SQS record buys
    a retry (every step here is idempotent) instead of stranding silently.
    """
    failures = 0
    for entity_id in _entities_linked_to_asset(tenant_id, asset_id):
        try:
            item = _repository.get(tenant_id, entity_id)
            if item is None or item.get("primary_asset_id") != asset_id:
                continue
            rows = _repository.list_relationships(tenant_id, entity_id)
            new_primary = next(
                (
                    candidate
                    for candidate in promotion_candidates(rows, exclude_asset_id=asset_id)
                    if _asset_is_live(tenant_id, candidate)
                ),
                None,
            )
            _repository.repoint_primary_asset(
                tenant_id,
                entity_id,
                expected_asset_id=asset_id,
                new_asset_id=new_primary,
                ctx=_system_ctx(),
            )
        except Exception:  # noqa: BLE001 — keep going; the batch record retries for all
            failures += 1
            logger.warning(
                "primary-asset re-point failed after asset tombstone",
                extra={"tenant_id": tenant_id, "entity_id": entity_id, "asset_id": asset_id},
                exc_info=True,
            )
    if failures:
        raise RuntimeError(
            f"primary-asset re-point failed for {failures} entities after tombstone of {asset_id}"
        )


def _refill_absent_primaries(tenant_id: str, asset_id: str) -> None:
    """A restored asset re-fills the primary slot of linked entities left without one.

    The inverse of :func:`_repoint_primaries_off_asset`: when the tombstoned
    primary had no live sibling the slot was CLEARED, so on restore the
    conditional first-link-wins write (``set_primary_asset_if_absent``) can
    legitimately claim it back. Entities that kept or re-chose a primary in the
    meantime are untouched — the condition only fires into an absent attribute.
    """
    failures = 0
    for entity_id in _entities_linked_to_asset(tenant_id, asset_id):
        try:
            _repository.set_primary_asset_if_absent(
                tenant_id, entity_id, asset_id, ctx=_system_ctx()
            )
        except Exception:  # noqa: BLE001 — keep going; the batch record retries for all
            failures += 1
            logger.warning(
                "primary-asset re-fill failed after asset restore",
                extra={"tenant_id": tenant_id, "entity_id": entity_id, "asset_id": asset_id},
                exc_info=True,
            )
    if failures:
        raise RuntimeError(
            f"primary-asset re-fill failed for {failures} entities after restore of {asset_id}"
        )


# ---------------------------------------------------------------------------
# Event routing
# ---------------------------------------------------------------------------


#: Lifecycle events that reconcile an endpoint's display from its row.
_ENTITY_LIFECYCLE_EVENTS = frozenset(
    {"EntityDeleted", "EntityTrashed", "EntityRestored", "EntityPurging"}
)


def tenant_erasing(tenant_id: str) -> bool:
    """Whether the tenant is deleted or being erased (its lifecycle row says ``deleted``)."""
    return _repository.tenant_erasing(tenant_id)


def process_event(event_id: str, tenant_id: str, detail_type: str, detail: dict) -> None:
    """Route one consumed event to the appropriate projection operation."""
    logger.info(
        "Processing read-plane event",
        extra={"event_id": event_id, "detail_type": detail_type, "tenant_id": tenant_id},
    )
    # Per-invocation ENTITYTYPE# row memo — spares get_entity_type_by_slug's
    # linear scan when one event resolves several endpoints of the same type.
    type_cache: dict[str, dict | None] = {}

    # RelationshipUpdated (an open-identity link rewritten in place)
    # re-projects the same document from the updated row.
    if detail_type in ("RelationshipCreated", "RelationshipUpdated"):
        source_id = detail.get("source_id") or ""
        relationship_id = detail.get("relationship_id") or ""
        if not source_id or not relationship_id:
            raise ValueError(f"Missing source_id/relationship_id in event {event_id}")
        _project_link(tenant_id, source_id, relationship_id, type_cache)
    elif detail_type == "AssetRelationshipCreated":
        asset_id = detail.get("asset_id") or ""
        relationship_id = detail.get("relationship_id") or ""
        if not asset_id or not relationship_id:
            raise ValueError(f"Missing asset_id/relationship_id in event {event_id}")
        # The asset is the forward row's source (see routes/asset_relationships.py).
        _project_link(tenant_id, asset_id, relationship_id, type_cache, source_is_asset=True)
    elif detail_type == "RelationshipDeleted":
        relationship_id = detail.get("relationship_id") or ""
        if not relationship_id:
            raise ValueError(f"Missing relationship_id in event {event_id}")
        search_gateway.delete_relationship(tenant_id, relationship_id)
    elif detail_type in _ENTITY_DISPLAY_EVENTS:
        # EntityMetadataUpdated AND MetadataAliasUpdated carry the entity id
        # as ``resource_id`` (contracts/events/entity-metadata-updated /
        # metadata-alias-updated schemas) — an alias move repoints the entity
        # row's production metadata mirror, so the display re-resolves here.
        entity_id = detail.get("entity_id") or detail.get("resource_id") or ""
        if not entity_id:
            raise ValueError(f"Missing entity_id in event {event_id}")
        _refresh_entity_display(tenant_id, entity_id, type_cache)
    elif detail_type in _ENTITY_LIFECYCLE_EVENTS:
        # EntityDeleted is the projection-removal trigger; Trashed, Restored
        # and Purging reconcile through the same row-based path, so they converge in any
        # order. A restore rebuilds the display (tombstone cleared); anything else
        # tombstones it with the status read from the row.
        entity_id = detail.get("entity_id") or ""
        if not entity_id:
            raise ValueError(f"Missing entity_id in event {event_id}")
        _refresh_entity_display(tenant_id, entity_id, type_cache)
    elif detail_type == "EntityMerged":
        merged_id = detail.get("merged_entity_id") or ""
        if not merged_id:
            raise ValueError(f"Missing merged_entity_id in event {event_id}")
        # Residual: REL# rows are not rewired on merge today — mirror the
        # store by tombstoning the merged endpoint's displays. The merged
        # ENTITY# row stays status=active, so a later EntityUpdated /
        # re-display / rebuild recomputes tombstone:false — this tombstone is
        # best-effort until the store rewires or deletes merged entities.
        _tombstone_entity(tenant_id, merged_id)
    elif detail_type in PUBLISH_DETAIL_TYPES:
        # Normalised by `domain.schema_events`. A block publish means the type's
        # presentation bindings may have moved, so the displays built from them are stale.
        detail = normalise_publish_detail(detail_type, detail)
        scope = detail.get("scope")
        if scope == "entity":
            _refresh_type_display(tenant_id, detail)
        elif scope == "asset":
            _refresh_asset_predicates(tenant_id)
        # Other scopes (relationship/collection/...) don't affect the read plane.
    elif detail_type in PRESENTATION_DETAIL_TYPES:
        # A mutable presentation PATCH. The sweep below touches EVERY entity of
        # the type (one read + one index update each), so it is gated on the
        # event's OWN before/after diff of the three display roles — an
        # icon/colour/plural/columns edit changes nothing a display sub-doc is
        # built from, and re-displaying a 100k-entity type for a colour change
        # is the cost this gate exists to refuse. The diff is event-internal
        # (`previous_presentation` rides the event) rather than against the
        # stored ENTITYTYPE# row, because the catalog worker consumes the same
        # event on another queue and may have already overwritten the row —
        # a row-based diff would race it and silently skip needed sweeps.
        detail = normalise_publish_detail(detail_type, detail)
        if detail.get("scope") == "entity":
            # Same status gate the catalog consumer applies, and reachable for the same
            # reason: `status` and `presentation` are independent branches of one PATCH,
            # so a single request can deprecate a block AND change its labels, emitting
            # this event with `status: deprecated`. The catalog worker ignores that so it
            # cannot resurrect a deleted row; here the cost is the argument — sweeping
            # every entity of a type that is being withdrawn is exactly the expensive work
            # the diff gate below exists to avoid. Two consumers of one event disagreeing
            # about which events count is how one of them later grows a bug.
            if str(detail.get("status") or "active") != "active":
                logger.info(
                    "Ignored presentation update for non-active block",
                    extra={
                        "tenant_id": tenant_id,
                        "entity_type_id": detail.get("name"),
                        "status": detail.get("status"),
                    },
                )
            elif _display_roles_changed(detail):
                _refresh_type_display(tenant_id, detail)
            else:
                logger.info(
                    "Presentation update changed no display role; sweep skipped",
                    extra={"tenant_id": tenant_id, "entity_type_id": detail.get("name")},
                )
    elif detail_type in SETTINGS_DETAIL_TYPES:
        # An in-place settings change (index flags, loose-blob switch, applies-to). Turning a
        # filter flag on can add a filterable asset field, so the predicate set is re-read; the
        # other scopes keep nothing this projector reads. A SYSTEM block's change names the
        # reserved partition, skipped inside the refresh: a tenant catches up through the
        # ContentIndexReconciled that change causes.
        if detail.get("scope") == "asset":
            _refresh_asset_predicates(tenant_id)
    elif detail_type == EventTypes.CONTENT_INDEX_RECONCILED:
        _refresh_after_reconcile(tenant_id, detail)
    elif detail_type in _ASSET_REFRESH_EVENTS:
        asset_id = detail.get("asset_id") or ""
        if not asset_id:
            raise ValueError(f"Missing asset_id in event {event_id}")
        _refresh_asset(tenant_id, asset_id)
        if detail_type == "AssetRestoredFromTrash":
            # The trash leg may have CLEARED primaries that had no live sibling
            # — restore is the moment they can be legitimately re-filled.
            _refill_absent_primaries(tenant_id, asset_id)
    elif detail_type in _ASSET_TOMBSTONE_EVENTS:
        asset_id = detail.get("asset_id") or ""
        if not asset_id:
            raise ValueError(f"Missing asset_id in event {event_id}")
        status = "trashed" if detail_type == "AssetMovedToTrash" else "gone"
        search_gateway.tombstone_endpoint(tenant_id, asset_id, "source", status=status)
        # The display tombstone above degrades the card to its monogram; this
        # re-points the entity at its next live linked image instead.
        _repoint_primaries_off_asset(tenant_id, asset_id)
    else:
        logger.debug("Ignoring unhandled detail type", extra={"detail_type": detail_type})


# ---------------------------------------------------------------------------
# Rebuild
# ---------------------------------------------------------------------------


def rebuild(payload: dict[str, Any]) -> dict[str, Any]:
    """Re-project a tenant's full read plane from the forward ``REL#`` rows.

    Direct-invoke payload: ``{"rebuild": {"tenant_id": "..."}}`` (routed by the
    handler before the SQS batch processor). Pages ``scan_relationships``,
    re-projects every edge, then sweeps stale documents — projections whose ``REL#``
    row is gone (deletion drift). Returns summary counts; ``asset_links`` counts the
    asset-sourced edges.
    """
    tenant_id = payload.get("tenant_id") or ""
    if not tenant_id:
        raise ValueError("rebuild payload requires tenant_id")

    # Recorded BEFORE paging: every document this rebuild re-projects (and any
    # document a concurrent event projects) is stamped projected_at >= this
    # instant, so the stale sweep below can never touch it.
    rebuild_start = utc_iso()
    counts = {"relationships": 0, "asset_links": 0}
    seen_ids: set[str] = set()
    type_cache: dict[str, dict | None] = {}
    predicate_fields = _predicate_fields(tenant_id)
    cursor: str | None = None
    while True:
        items, cursor = _repository.scan_relationships(tenant_id, cursor=cursor)
        for forward in items:
            kind = _project_forward_row(
                tenant_id, forward, type_cache=type_cache, predicate_fields=predicate_fields
            )
            counts["relationships" if kind == "relationship" else "asset_links"] += 1
            relationship_id = forward.get("relationship_id") or ""
            if relationship_id:
                seen_ids.add(relationship_id)
        if not cursor:
            break

    # Deletion-drift sweep: any doc still carrying projected_at < rebuild_start
    # was NOT re-projected above — its REL# row is gone. Docs (re)projected by
    # events DURING the rebuild carry a fresh projected_at >= rebuild_start and
    # are structurally excluded by the range filter; the seen-id diff shields
    # this pass's own not-yet-searchable writes (refresh lag).
    stale_deleted = 0
    stale_deleted += search_gateway.delete_stale_docs(
        tenant_id, before=rebuild_start, exclude_ids=seen_ids
    )

    summary = {"tenant_id": tenant_id, **counts, "stale_docs_deleted": stale_deleted}
    logger.info("Read-plane rebuild complete", extra=summary)
    return summary


# ---------------------------------------------------------------------------
# Primary-asset reconcile (direct-invoke repair)
# ---------------------------------------------------------------------------


def reconcile_primary_assets(payload: dict[str, Any]) -> dict[str, Any]:
    """Heal a tenant's ``primary_asset_id`` bookkeeping. Direct-invoke repair.

    The automatic lifecycle is best-effort at two call sites (the link-create
    auto-assign and the unlink re-point both swallow failures so the user's
    request never fails for bookkeeping), which means a failure there strands
    an entity until the NEXT link or a manual ``PUT`` — previously the only
    healers. This is the sweep that closes that gap. It pages the tenant's
    forward ``REL#`` rows once, groups the asset links per entity, and fixes
    three states:

    - **absent-with-links** — no primary but live asset links exist → assign
      the oldest live candidate (``set_primary_asset_if_absent``, so a
      concurrent assignment is never clobbered);
    - **dead primary** — the primary's asset is purged, trashed, or a
      fabricated id that never existed → re-point to the oldest OTHER live
      candidate, or clear;
    - **unlinked primary** — the primary is no longer among the entity's links
      (a failed unlink re-point) → same re-point.

    Every write is the same conditional the event paths use, so the sweep can
    race them (and a human ``PUT``) safely; a lost condition means someone
    else already fixed it. Entities with a primary but NO asset links at all
    are out of scope — the relationship scan cannot see them — and they
    degrade to a monogram harmlessly.

    Liveness asks the assets API (:func:`_asset_is_live`), which reads the asset's own
    records, so a freshly created asset is live at once.

    Payload: ``{"tenant_id": "..."}``. Returns summary counts.
    """
    tenant_id = payload.get("tenant_id") or ""
    if not tenant_id:
        raise ValueError("reconcile_primary_assets payload requires tenant_id")

    links_by_entity: dict[str, list[dict[str, Any]]] = {}
    cursor: str | None = None
    while True:
        items, cursor = _repository.scan_relationships(tenant_id, cursor=cursor)
        for forward in items:
            if forward.get("source_type") == ASSET_ENDPOINT_KIND:
                entity_id = str(forward.get("target_id") or "")
                if entity_id:
                    links_by_entity.setdefault(entity_id, []).append(forward)
        if not cursor:
            break

    live_memo: dict[str, bool] = {}

    def _is_live(asset_id: str) -> bool:
        if asset_id not in live_memo:
            live_memo[asset_id] = _asset_is_live(tenant_id, asset_id)
        return live_memo[asset_id]

    counts = {"entities_examined": 0, "assigned": 0, "repointed": 0, "cleared": 0}
    for entity_id, rows in links_by_entity.items():
        item = _repository.get(tenant_id, entity_id)
        if item is None or item.get("status") == "deleted":
            continue
        counts["entities_examined"] += 1
        candidates = promotion_candidates(rows)
        current = str(item.get("primary_asset_id") or "")
        if not current:
            best = next((c for c in candidates if _is_live(c)), None)
            if best and _repository.set_primary_asset_if_absent(
                tenant_id, entity_id, best, ctx=_system_ctx()
            ):
                counts["assigned"] += 1
            continue
        if current in linked_asset_ids(rows) and _is_live(current):
            continue  # healthy — the common case
        new_primary = next((c for c in candidates if c != current and _is_live(c)), None)
        if _repository.repoint_primary_asset(
            tenant_id,
            entity_id,
            expected_asset_id=current,
            new_asset_id=new_primary,
            ctx=_system_ctx(),
        ):
            counts["repointed" if new_primary else "cleared"] += 1

    summary = {"tenant_id": tenant_id, **counts}
    logger.info("Primary-asset reconcile complete", extra=summary)
    return summary
