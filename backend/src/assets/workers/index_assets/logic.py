"""Business logic for asset indexing — route four-axis events to OpenSearch ops.

Asset mutations re-index the denormalised asset tree (read via the repository,
assembled by infra.tree). Trash/restore are partial status updates; permanent
delete removes the document.
"""

import os
from dataclasses import asdict
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from domain.access_envelope import build_access_envelope
from domain.base_metadata import base_value
from domain.global_metadata import named_namespaces
from domain.lifecycle import LifecycleState, holds_of, lifecycle_of, rev_of, state_of
from domain.media_timeline import search_projection as timeline_search_projection
from domain.original_source import select_tier1_representation
from domain.representation_search import (
    active_representations,
    facet_fields,
    representation_members,
)
from domain.source_facts import search_projection as source_search_projection
from domain.storage_tier import StorageTier, classify_location, storage_tier_for
from infra.entity_links import (
    EMPTY_LINKS,
    EntityLinks,
    assets_linked_to_entity,
    entity_links_for_asset,
)
from infra.repositories import AssetRepository
from infra.tree import assemble_tree

from shared_utilities.collection_membership import ITEMS_ATTRIBUTE, collection_ids_of
from shared_utilities.document_events import (
    document_deleted,
    document_indexed,
    publish_document_events,
)
from shared_utilities.loose_index import index_namespace_value
from shared_utilities.provenance import search_projection
from shared_utilities.tenant_index import is_index_not_found

try:  # Lambda runtime: the handler's directory is the import root (flat modules)
    import search_gateway

    from models import AssetIndexDocument
except ModuleNotFoundError:  # tests import as a package (backend/src/assets on path)
    from workers.index_assets import search_gateway
    from workers.index_assets.models import AssetIndexDocument

#: ``DocumentKind.ASSET``. The plain value keeps this module off ``content_indexes``: the
#: indexer reaches the index only through its search gateway.
_ASSET_KIND = "asset"

logger = Logger()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

_DYNAMO_KEYS = ("PK", "SK", "GSI1PK", "GSI1SK", "entity_type")


def _clean(node: dict) -> dict:
    """Recursively drop DynamoDB structural keys from an assembled tree node."""
    out: dict = {}
    for key, value in node.items():
        if key in _DYNAMO_KEYS:
            continue
        if isinstance(value, list):
            out[key] = [_clean(v) if isinstance(v, dict) else v for v in value]
        elif isinstance(value, dict):
            out[key] = _clean(value)
        else:
            out[key] = value
    return out


# Thumbnail selector, keyed on the registry's TYPE axis rather than on a name prefix.
# The previous ``startswith("thumbnail")`` check silently stopped matching the moment
# A still would then have indexed with no thumbnail path, which reads in the UI as
# "this asset has no thumbnail" rather than as a bug.
# Mirrors media_delivery.kind_for_purpose, which maps ``still/*`` -> /media/thumb.
#: The still subtypes that ARE a single displayable grid image, most-preferred
#: first. Matched EXACTLY — deliberately NOT the ``still/`` type prefix.
#:
#: ``still/filmstrip`` is also a ``still/*`` purpose, but it is a scrub-bar FRAME
#: SEQUENCE whose managed Location is a directory PREFIX (``.../v1/``), not a single
#: object. Selecting it produced a ``/media/thumb/.../v1/`` path that the media plane
#: answers with 403 (CloudFront OAC GET on a key that is a prefix, not an object) —
#: the "random broken thumbnail" on search-backed surfaces (dashboard, search grid),
#: random because it depended on representation iteration order. ``summary_media``
#: (the list/detail read) already matched ``still/thumbnail`` exactly and warned that
#: this indexer must agree; it did not. It does now.
_THUMBNAIL_PURPOSES = ("still/thumbnail", "still/poster")
# No `_SOURCE_ORIGINAL_PURPOSE`: the asset's format anchors on creation PROVENANCE now,
# not on a purpose — see `_extract_format`. Purposes are mutable, so anchoring on one
# meant the asset's format changed the first time anyone promoted a representation.
_MEDIA_THUMB_PREFIX = "/media/thumb/"
#: Canonical purpose of the watchable proxy, and its CloudFront behavior prefix.
#: Matched exactly (not by the ``proxy/`` type prefix): only the viewing proxy is
#: the copy the player streams — editing/web proxies are not the grid's default.
_VIEWING_PROXY_PURPOSE = "proxy/viewing"
_MEDIA_PROXY_PREFIX = "/media/proxy/"


def _s3_key(uri: str) -> str:
    """Return the object key from an ``s3://bucket/key`` URI ("" if absent)."""
    rest = uri[len("s3://") :] if uri.startswith("s3://") else uri
    _, _, key = rest.partition("/")
    return key


def _extract_format(reps: list[dict]) -> str | None:
    """Open format axis (mp4/jpg/…) of the **connector-intake** representation.

    A later change replaced two things here, both of which were wrong rather
    than merely imprecise:

    * it anchored on the ``source_original`` **purpose**, and purposes are
      **mutable** — promoted ``source_original`` → ``+original``, with a
      ``RepresentationPurposesChanged`` event for exactly that — so the asset's
      format would silently start coming from a different representation the first
      time anyone promoted a rep;
    * it **fell back to the first representation**, which lets a *derived* rep
      supply the asset's format. That is the anti-rollup rule broken from the
      other end: a proxy's format presented as the asset's.

    The anchor is now creation provenance (``produced_by.kind ==
    "connector_run"``), which ``register_new_asset`` stamps at intake and
    ``reclassify_representation`` never touches — so it is stable across
    zero-copy promotes.

    ``None`` when no connector-intake rep exists. A filter on a missing field
    matches nothing, so such an asset is absent from a format facet rather than
    present under a proxy's format.
    """
    rep = select_tier1_representation(reps)
    if rep is None:
        return None
    for comp in rep.get("components") or []:
        fmt = comp.get("format")
        if fmt:
            return str(fmt)
    return None


def _extract_thumbnail_path(reps: list[dict]) -> str | None:
    """Unsigned ``/media/thumb/{key}`` path for a managed thumbnail Location.

    Prefers ``still/thumbnail`` (the grid/list image), then ``still/poster``.
    NEVER ``still/filmstrip`` — its Location is a frame-sequence PREFIX, not a
    single image, and a prefix path 403s at the media plane. A managed Location
    whose key is empty or ends in ``/`` (a prefix, not an object) is skipped as a
    final guard against any prefix-shaped still slipping through.
    """
    for wanted in _THUMBNAIL_PURPOSES:
        for rep in reps:
            purposes = {str(p) for p in (rep.get("purposes") or [])}
            if wanted not in purposes:
                continue
            for comp in rep.get("components") or []:
                for loc in comp.get("locations") or []:
                    if loc.get("origin") == "managed" and loc.get("uri"):
                        key = _s3_key(str(loc["uri"]))
                        if key and not key.endswith("/"):
                            return f"{_MEDIA_THUMB_PREFIX}{key.lstrip('/')}"
    return None


def _extract_proxy_path(reps: list[dict]) -> str | None:
    """Unsigned ``/media/proxy/{key}`` path for the managed viewing-proxy Location.

    The watchable copy the player and grid stream. Embedding it in the search doc
    lets a result card play with a single call — no ``POST /assets/{id}/resolve``
    and no ``POST /media/sign-url``, the tenant media-session cookie authorizes the
    load. Mirrors ``summary_media.proxy_path_from_rows`` so the search index and the
    list/detail reads agree on what an asset's proxy is.
    """
    for rep in reps:
        purposes = {str(p) for p in (rep.get("purposes") or [])}
        if _VIEWING_PROXY_PURPOSE not in purposes:
            continue
        for comp in rep.get("components") or []:
            for loc in comp.get("locations") or []:
                if loc.get("origin") == "managed" and loc.get("uri"):
                    key = _s3_key(str(loc["uri"]))
                    if key:
                        return f"{_MEDIA_PROXY_PREFIX}{key.lstrip('/')}"
    return None


def _asset_provenance(reps: list[dict]) -> dict:
    """Search facets of the asset's original representation's stamp (``{}`` when none).

    The tier-1 (connector-intake / original) representation is what the asset IS;
    proxies and thumbnails a pipeline later produced have their own stamps and do
    not describe the asset's origin.
    """
    rep = select_tier1_representation(reps)
    stamp = (rep or {}).get("provenance") if isinstance(rep, dict) else None
    return search_projection(stamp) if stamp else {}


def _extract_purposes(reps: list[dict]) -> list[str]:
    """Sorted union of all representation purposes on the asset.

    Lets search filter/facet on which representations an asset actually has
    (e.g. only assets that already carry a ``proxy`` or ``thumbnail``).
    """
    seen: set[str] = set()
    for rep in reps:
        for purpose in rep.get("purposes") or []:
            seen.add(str(purpose))
    return sorted(seen)


#: Coldest-first, for the asset-level rollup: an asset with one offline file is offline.
_STORAGE_TIER_RANK = {StorageTier.OFFLINE: 0, StorageTier.NEARLINE: 1, StorageTier.ONLINE: 2}


def _extract_storage_tier(reps: list[dict], effective_class: str | None) -> str:
    """The asset's storage tier: the coldest tier of any current Location's bytes.

    Derived through the one classification every reader uses (``domain.storage_tier``),
    so an Intelligent-Tiering object in an archive access tier counts as offline here
    exactly as it does in resolve. Falls back to the stored ``effective_storage_class``
    when the tree carries no Locations (a freshly created asset).
    """
    tiers: list[StorageTier] = []
    for rep in reps:
        for comp in rep.get("components") or []:
            for loc in comp.get("locations") or []:
                if loc.get("storage_status") in ("superseded", "deleted", "delete_marker"):
                    continue
                tiers.append(classify_location(loc).storage_tier)
    if not tiers:
        return storage_tier_for(effective_class).value
    return min(tiers, key=lambda t: _STORAGE_TIER_RANK[t]).value


def source_file_named_values(
    repository, tenant_id: str, asset_id: str, source_representation_id: str | None
) -> dict:
    """The named values of the asset's SOURCE file, keyed by namespace.

    The asset's technical and embedded values are its source file's (a view of the file's tag
    rows, never a second copy), so only that file's current version is read: another file's
    values are stored and never indexed here. No pointer, no file, no tag rows: empty.

    Never raises, for the same reason :func:`build_namespace_metadata` never does.
    """
    if not source_representation_id:
        return {}
    try:
        rep = repository.get_representation(tenant_id, asset_id, source_representation_id)
        version_id = str((rep or {}).get("current_version_id") or "")
        if not version_id:
            return {}
        metas = repository.list_embedded_block_metas(
            tenant_id, asset_id, source_representation_id, version_id
        )
        return {
            namespace: entry["value"]
            for namespace, entry in named_namespaces(metas).items()
            if entry["value"]
        }
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not read the source file's named values",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return {}


def build_namespace_metadata(
    repository,
    tenant_id: str,
    asset_id: str,
    mirror: dict | None = None,
    source_representation_id: str | None = None,
) -> dict:
    """Approved namespace metadata for one asset, keyed by namespace.

    `get_asset_tree` deliberately EXCLUDES the asset table's namespace-metadata rows (filtered by
    `entity_type`), so this is a separate read — the same shape the segment
    projection uses: the alias row names the version, the version row carries the
    payload.

    **Production only.** A candidate version reaching search would make unapproved
    metadata searchable, which is the rule C.5/D.2 apply to segments for exactly the
    same reason. The candidate pointer is never read, so it cannot leak.

    A namespace in the core's ``mirror`` with no alias row at all is a flat value
    that has never been versioned (the ``descriptive.base`` tags a registration
    stores); it is production by definition (its first write materializes it as
    version 1), so it is projected from the mirror.

    Never raises. Enrichment must not fail indexing: an asset searchable without its
    technical metadata is far better than an asset that is not searchable at all.
    """
    try:
        aliases = repository.list_meta_aliases(tenant_id, asset_id) or []
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not list asset metadata namespaces",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return {}

    metadata: dict = {}
    aliased = {str((alias or {}).get("namespace")) for alias in aliases}
    for namespace, value in (mirror or {}).items():
        if namespace not in aliased and isinstance(value, dict) and value:
            metadata[str(namespace)] = value
    for alias in aliases:
        namespace = (alias or {}).get("namespace")
        production = (alias or {}).get("production")
        if not namespace or production is None:
            # No production pointer means nothing is approved for this namespace.
            continue
        try:
            row = repository.get_meta_version(tenant_id, asset_id, str(namespace), int(production))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not read an approved metadata version",
                extra={"asset_id": asset_id, "namespace": namespace, "error": str(exc)},
            )
            continue
        value = (row or {}).get("value")
        if isinstance(value, dict) and value:
            metadata[str(namespace)] = value
    # The source file's named values: the asset's global namespaces.
    metadata.update(
        source_file_named_values(repository, tenant_id, asset_id, source_representation_id)
    )
    return metadata


def apply_index_shape(tenant_id: str, metadata: dict) -> dict:
    """Keep of each namespace's stored value only what the content index receives.

    Named keys whose value fits their declared type, plus the ``_loose`` blob when the block is
    open with its switch on; a loose key goes nowhere otherwise (R-12 to R-14). A namespace with
    no projection row has not been announced to this domain yet, so its value is passed through
    as it was before, rather than dropping values the mapping may already carry.
    """
    if not metadata:
        return {}
    shapes = {
        str(row.get("namespace")): row
        for row in _repository.list_namespace_eligibility(tenant_id)
        if row.get("field_types") or row.get("open") or row.get("loose_blob_index")
    }
    shaped: dict = {}
    for namespace, value in metadata.items():
        row = shapes.get(namespace)
        if row is None:
            shaped[namespace] = value
            continue
        indexed = index_namespace_value(
            value,
            row.get("field_types") or {},
            open=bool(row.get("open")),
            loose_blob_index=bool(row.get("loose_blob_index")),
        )
        if indexed:
            shaped[namespace] = indexed
    return shaped


def _build_index_document(
    tree: dict,
    metadata: dict | None = None,
    *,
    entity_links: EntityLinks | None = None,
) -> dict:
    """Build a denormalised OpenSearch document from the assembled asset tree.

    ``entity_links`` is read from the entities table by the caller (``infra.entity_links``),
    because the asset tree does not carry entity links — they are entity-service truth.
    The resolver sorts and de-duplicates, so two reads of the same graph produce a
    byte-identical document.
    """
    clean = _clean(tree)
    # Removed renditions go before any extractor runs, so every field carries active
    # renditions only.
    reps = active_representations(clean.get("representations", []))
    links = entity_links or EMPTY_LINKS
    timeline = timeline_search_projection(clean.get("media_timeline"))
    source = source_search_projection(clean)
    doc = AssetIndexDocument(
        asset_id=clean.get("asset_id", ""),
        tenant_id=clean.get("tenant_id", ""),
        title=clean.get("title", ""),
        asset_type=clean.get("asset_type", ""),
        status=clean.get("status", ""),
        connector_id=clean.get("connector_id"),
        rev=rev_of(clean),
        hold_count=len(holds_of(clean)),
        lifecycle_at=(lifecycle_of(clean).get("at") or None),
        group_key=clean.get("group_key"),
        # descriptive.base, denormalized to the top level that the search profile,
        # facets, suggestions and entity predicates bind to. Read from the core's
        # mirror, which always holds the production value.
        description=base_value(clean).get("description") or None,
        tags=list(base_value(clean).get("tags") or []),
        collection_ids=collection_ids_of(clean.get(ITEMS_ATTRIBUTE)),
        projects=list(clean.get("projects", []) or []),
        effective_storage_class=clean.get("effective_storage_class"),
        effective_storage_status=clean.get("effective_storage_status"),
        storage_tier=_extract_storage_tier(reps, clean.get("effective_storage_class")),
        compliance_status=clean.get("compliance_status", "unvalidated"),
        format=_extract_format(reps),
        thumbnail_path=_extract_thumbnail_path(reps),
        proxy_path=_extract_proxy_path(reps),
        purposes=_extract_purposes(reps),
        metadata=metadata or {},
        provenance=_asset_provenance(reps),
        # One member per representation from its technical shape, never the raw rows
        # (the mapped track fields were never filled when the rows went in as-is).
        representations=representation_members(reps),
        **facet_fields(reps),
        relationships=clean.get("relationships", []),
        **links.document_fields(),
        created_by=clean.get("created_by", ""),
        created_at=clean.get("created_at", ""),
        updated_at=clean.get("updated_at", ""),
        indexed_at=datetime.now(UTC).isoformat(),
        # Mirrors `search_gateway._doc_id`, and is written INTO the document so the
        # sort tiebreak can read it as a field. A tiebreak on `_id` would work for
        # ordering but cannot be returned in `sort`, so the cursor could not encode it.
        doc_id=f"{clean.get('tenant_id', '')}:{clean.get('asset_id', '')}",
        access=build_access_envelope(projects=clean.get("projects")),
        media_timeline=timeline,
        live_state="live" if (timeline or {}).get("liveness") == "live" else None,
        source=source,
        source_system=(source or {}).get("system"),
        removed_at_source=True if (source or {}).get("removedAtSource") else None,
    )
    return asdict(doc)


def _fetch_and_index(tenant_id: str, asset_id: str) -> None:
    """Read the full asset tree and (re)index it in OpenSearch.

    The projection sequence is allocated BEFORE the source is read, so of two
    overlapping rebuilds the one that read later always carries the higher
    ``doc_seq`` and wins. A ``purging`` asset is not indexed: purge removes it.
    """
    doc_seq = _repository.next_doc_seq(tenant_id, asset_id)
    rows = _repository.get_asset_tree(tenant_id, asset_id)
    if not rows:
        logger.warning(
            "Asset tree not found for indexing",
            extra={"tenant_id": tenant_id, "asset_id": asset_id},
        )
        # A purged or erased asset: do not leave the allocation above as a SEQ row. The
        # erasure worker's closing pass removes any row written before the rows went.
        _repository.discard_doc_seq(tenant_id, asset_id)
        return
    tree = assemble_tree(rows)
    if state_of(tree) is LifecycleState.PURGING:
        logger.info(
            "Asset is purging; not indexing", extra={"tenant_id": tenant_id, "asset_id": asset_id}
        )
        return
    metadata = build_namespace_metadata(
        _repository,
        tenant_id,
        asset_id,
        mirror=tree.get("metadata") or {},
        source_representation_id=tree.get("source_representation_id"),
    )
    doc = _build_index_document(
        tree,
        apply_index_shape(tenant_id, metadata),
        # Any event that names this asset reindexes it, so an entity link event routed
        # here (see AssetEntityLinkIndexRule) rebuilds the document with the new links.
        entity_links=entity_links_for_asset(tenant_id, asset_id),
    )
    # A write the index refused as stale is not announced: a newer one already was.
    try:
        indexed = search_gateway.index_asset(doc, doc_seq=doc_seq)
    except Exception as exc:  # noqa: BLE001 - re-raised unless the asset is gone too
        if is_index_not_found(exc) and (
            # Marker first, rows second: the worker removes the marker only after the rows
            # are gone, so no marker means the rows are read after they were deleted.
            _repository.tenant_erasing(tenant_id)
            or not _repository.get_asset_tree(tenant_id, asset_id)
        ):
            # The tenant's erasure removed the index (and the asset's rows, or soon will)
            # while this event was in flight. Nothing is worth indexing: no park, no retry,
            # no error.
            logger.info(
                "Index is gone and the tenant is erased or being erased; dropping the late"
                " index event",
                extra={"tenant_id": tenant_id, "asset_id": asset_id},
            )
            _repository.discard_doc_seq(tenant_id, asset_id)
            return
        raise
    if indexed:
        publish_document_events([document_indexed(tenant_id, _ASSET_KIND, asset_id, doc_seq)])


def _delete_document(tenant_id: str, asset_id: str) -> None:
    """Delete the asset's document and announce it (``DocumentDeleted``).

    The sequence is the next one after the last allocated, read without writing: the
    purge has removed the asset's rows, and an allocation here would recreate its SEQ row.
    """
    search_gateway.delete_asset(tenant_id, asset_id)
    doc_seq = (_repository.current_doc_seq(tenant_id, asset_id) or 0) + 1
    publish_document_events([document_deleted(tenant_id, _ASSET_KIND, asset_id, doc_seq)])


#: Entity-service events that change which entity ids an asset's documents carry without
#: naming the asset (0 freshness). Each is resolved to the affected assets
#: through the entities table's reverse rows and every one of them is reindexed.
_ENTITY_GRAPH_EVENTS = frozenset(
    {
        "RelationshipCreated",
        "RelationshipDeleted",
        "EntityMerged",
        "EntityDeleted",
        # Lifecycle: EntityDeleted stays the removal trigger; these
        # carry the same meaning and reconcile from the row, so any arrival order converges.
        "EntityTrashed",
        "EntityRestored",
        "EntityPurging",
        # Names ride the media documents, so a rename or an alias
        # change is a link change too.
        "EntityUpdated",
        "EntityCreated",
    }
)


def _entity_endpoints(detail_type: str, detail: dict) -> list[str]:
    """The entity ids whose linked assets an entity-graph event makes stale."""
    if detail_type == "EntityMerged":
        return [e for e in (detail.get("merged_entity_id"), detail.get("canonical_entity_id")) if e]
    if detail_type in {
        "EntityDeleted",
        "EntityTrashed",
        "EntityRestored",
        "EntityPurging",
        "EntityUpdated",
        "EntityCreated",
    }:
        return [detail.get("entity_id") or ""]
    # Relationship events: both endpoints, minus any asset endpoint (an asset-sourced edge
    # is routed to the asset itself above).
    return [
        str(detail.get(key) or "")
        for key, kind in (("source_id", "source_type"), ("target_id", "target_type"))
        if detail.get(key) and str(detail.get(kind) or "") != "asset"
    ]


def _reindex_assets_linked_to(tenant_id: str, detail_type: str, detail: dict) -> None:
    """Reindex every asset whose documents mention an endpoint of an entity-graph event.

    Type-agnostic by design: the resolver follows any relationship type one hop out, so any
    edge between two entities can change what an asset is related to. The fan-out reads the
    incoming link copies (direct assets, then assets of entities linking to the endpoint),
    which mirrors the forward resolver's one-hop bound. Nothing linked means nothing to do.
    """
    assets: set[str] = set()
    for entity_id in _entity_endpoints(detail_type, detail):
        if entity_id:
            assets.update(assets_linked_to_entity(tenant_id, entity_id))
    logger.info(
        "Entity graph event; reindexing linked assets",
        extra={"detail_type": detail_type, "assets": len(assets)},
    )
    for asset_id in sorted(assets):
        _fetch_and_index(tenant_id, asset_id)


#: Asset↔asset edge events. The producer (`domain.events.AssetRelationshipAdded` /
#: `AssetRelationshipRemoved`) names the two endpoints `source_asset_id` and
#: `target_asset_id`; there is no `asset_id`.
_ASSET_EDGE_EVENTS = frozenset({"AssetRelationshipAdded", "AssetRelationshipRemoved"})


def _reindex_edge_endpoints(event_id: str, tenant_id: str, detail_type: str, detail: dict) -> None:
    """Reindex BOTH endpoints of an asset↔asset edge.

    The source's `relationships` list holds the edge, and the target is refreshed with it so
    neither document goes stale. A missing endpoint is a malformed event, not "nothing to
    index", so it fails the record rather than leaving one document silently stale.
    """
    endpoints = [str(detail.get(key) or "") for key in ("source_asset_id", "target_asset_id")]
    if not all(endpoints):
        logger.error(
            "Missing source_asset_id or target_asset_id in relationship event",
            extra={"event_id": event_id, "detail_type": detail_type},
        )
        raise ValueError(f"Missing source_asset_id or target_asset_id in event {event_id}")
    logger.info(
        "Asset relationship event; reindexing both endpoints",
        extra={"event_id": event_id, "detail_type": detail_type, "asset_ids": endpoints},
    )
    for asset_id in dict.fromkeys(endpoints):
        _fetch_and_index(tenant_id, asset_id)


def process_event(event_id: str, tenant_id: str, detail_type: str, detail: dict) -> None:
    """Route a four-axis asset event to the appropriate OpenSearch operation."""
    if detail_type in _ASSET_EDGE_EVENTS:
        _reindex_edge_endpoints(event_id, tenant_id, detail_type, detail)
        return
    asset_id = detail.get("asset_id") or ""
    # An unlink names its endpoints as `source_id`/`source_type`, not `asset_id`. An
    # asset-sourced edge concerns that asset directly.
    if (
        not asset_id
        and detail_type == "RelationshipDeleted"
        and str(detail.get("source_type") or "") == "asset"
    ):
        asset_id = detail.get("source_id") or ""
    if not asset_id and detail_type in _ENTITY_GRAPH_EVENTS:
        # An entity↔entity edge, a merge or a delete names no asset, yet changes the related
        # ids on every asset document that reaches an endpoint (0).
        _reindex_assets_linked_to(tenant_id, detail_type, detail)
        return
    if not asset_id:
        logger.error(
            "Missing asset_id in event detail",
            extra={"event_id": event_id, "detail_type": detail_type},
        )
        raise ValueError(f"Missing asset_id in event {event_id}")

    if str(detail.get("grain") or "") == "segment":
        # Segment-grain metadata events (a lane write, alias move or redaction) cannot
        # change the asset document: it carries no segment payload, and segment
        # documents are rebuilt by the segment indexer from the table stream. On a live
        # lane one lands every minute; re-reading the tree for each is pure cost. The
        # EventBridge rule already drops the types that are only ever segment-grain;
        # this covers AssetMetadataUpdated / MetadataAliasUpdated, which serve both
        # grains.
        logger.debug(
            "Segment-grain event; the asset document is unaffected",
            extra={"event_id": event_id, "detail_type": detail_type, "asset_id": asset_id},
        )
        return

    logger.info(
        "Processing asset event",
        extra={"event_id": event_id, "detail_type": detail_type, "asset_id": asset_id},
    )

    if detail_type == "AssetPermanentlyDeleted":
        _delete_document(tenant_id, asset_id)
    else:
        # Every lifecycle change (trash, restore, archive, hold) is a full rebuild from
        # the consistent core, not a partial status write: a partial update could
        # reorder against a concurrent rebuild and leave a trashed asset visible.
        # AssetCreated / RepresentationRegistered / ComponentLocationAdded /
        # RepresentationRemoved (the rebuilt document no longer lists it) /
        # RepresentationSuperseded / EffectiveStorageClassChanged / AssetMetadataUpdated /
        # AssetStatusChanged / AssetEditionCreated / ... -> full re-index.
        _fetch_and_index(tenant_id, asset_id)
