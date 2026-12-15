"""Segment indexing logic — project a lane's production chunks into search.

**Driven by the assets table's DynamoDB stream**, filtered by the ESM to the lane's
chunk items and the asset's core row (live-source-read-efficiency, task 3.1):

    C#{c}  on a lane partition   a chunk of production changed -> re-project THAT chunk
                                 (INSERT/MODIFY), or withdraw it (REMOVE: TTL expiry)
    STATE  on a lane partition   `purged_at` set -> withdraw the lane's documents
    META#CORE                    denormalised facets changed -> update every document of
                                 the asset in place (no lane is re-read); REMOVE ->
                                 withdraw the asset's documents

The chunk is the unit of work. Production is one item per chunk and a write touches only
its chunks, so a live window costs one chunk's projection whatever the lane's age, and a
re-run of a past range re-projects exactly the chunks it changed. Documents carry the
chunk (``chunk_start_ms``) and are versioned by its ``rev`` (``external_gte``), so two
projections of one chunk racing land in either order and the newer wins.

Pending versions, history images, appends' records and summaries (``P#``, ``H#``,
``V#``/``VA#``, ``SUM#``) are never indexed: the filter admits chunk base items only,
and a chunk holds production and nothing else — so unapproved content cannot reach
search (C.5/D.2) without any alias to watch.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.access_envelope import build_access_envelope
from domain.lane_time import chunk_start_ms, ns_to_ms
from domain.namespace_eligibility import (
    NamespaceEligibilityProjection,
    NamespaceEligibilityUnknown,
    load_eligibility,
)
from domain.segment_units import GranularityPolicyUnusable, build_units
from infra import keys
from infra.entity_links import (
    EMPTY_LINKS,
    EntityLinks,
    assets_linked_to_entity,
    entity_links_for_asset,
)
from infra.lane_repository import LaneRepository
from infra.repositories import AssetRepository
from infra.segment_evidence import (
    EMPTY_CONTEXT,
    EvidenceContext,
    evidence_context_for_asset,
    evidence_fields,
    segment_evidence,
)

from shared_utilities.collection_membership import ITEMS_ATTRIBUTE, collection_ids_of
from shared_utilities.provenance import search_projection

try:  # Lambda runtime: the handler's directory is the import root (flat modules)
    import search_gateway

    from models import DISPLAY_FIELDS, DOCUMENT_KIND_SEGMENT, SegmentIndexDocument
except ModuleNotFoundError:  # tests import as a package (backend/src/assets on path)
    from workers.index_segments import search_gateway
    from workers.index_segments.models import (
        DISPLAY_FIELDS,
        DOCUMENT_KIND_SEGMENT,
        SegmentIndexDocument,
    )

logger = Logger()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: SK families this projection reacts to on the ASSET partition. The lane partition's
#: families are recognised by ``infra.keys`` (``is_chunk_base_sk``, ``sk_lane_state``).
_SK_META_CORE = "META#CORE"


@dataclass(frozen=True)
class StreamTrigger:
    """What one stream record asks the projection to do.

    ``kind="chunk"`` re-projects one chunk of one lane (``chunk`` is its index; a REMOVE
    sets ``removed``); ``kind="lane_purged"`` withdraws one lane; ``kind="asset"`` updates
    the asset-level fields on every document of the named asset;
    ``kind="delete"`` withdraws an asset's documents.
    """

    kind: str
    tenant_id: str
    asset_ids: tuple[str, ...]
    namespace: str | None = None
    chunk: int | None = None
    removed: bool = False


def _asset_from_pk(pk: str) -> tuple[str, str] | None:
    """(tenant_id, asset_id) from ``TENANT#{t}#ASSET#{id}``, or None (a lane PK is not
    an asset PK — see :func:`keys.lane_identity_from_pk`)."""
    parts = pk.split("#")
    if len(parts) != 4 or parts[0] != "TENANT" or parts[2] != "ASSET":
        return None
    return parts[1], parts[3]


def classify_stream_record(record: dict) -> StreamTrigger | None:
    """Decide what a DynamoDB stream record means for the segment projection.

    The assets table is single-table, so most SK families are irrelevant here. The
    ESM filters exclude them before invocation; this function is the second line
    and must stay inert for anything unexpected rather than guessing.
    """
    dynamo = record.get("dynamodb") or {}
    record_keys = dynamo.get("Keys") or {}
    pk = ((record_keys.get("PK") or {}).get("S")) or ""
    sk = ((record_keys.get("SK") or {}).get("S")) or ""
    if not pk or not sk:
        return None

    lane = keys.lane_identity_from_pk(pk)
    if lane is not None:
        tenant_id, asset_id, namespace = lane
        if keys.is_chunk_base_sk(sk):
            return StreamTrigger(
                kind="chunk",
                tenant_id=tenant_id,
                asset_ids=(asset_id,),
                namespace=namespace,
                chunk=keys.chunk_of_sk(sk),
                removed=record.get("eventName") == "REMOVE",
            )
        if sk == keys.sk_lane_state():
            new_image = dynamo.get("NewImage") or {}
            if record.get("eventName") == "REMOVE" or new_image.get("purged_at"):
                return StreamTrigger(
                    kind="lane_purged",
                    tenant_id=tenant_id,
                    asset_ids=(asset_id,),
                    namespace=namespace,
                )
        return None

    identity = _asset_from_pk(pk)
    if identity is None:
        return None
    tenant_id, asset_id = identity

    if sk == _SK_META_CORE:
        # The core row's REMOVAL is the direct expression of "this asset is gone" (trash
        # purge cascade-deletes the tree); a deleted asset keeping a searchable
        # transcript is not a failure worth risking on delivery order.
        if record.get("eventName") == "REMOVE":
            return StreamTrigger(kind="delete", tenant_id=tenant_id, asset_ids=(asset_id,))
        if not _denormalised_columns_changed(dynamo):
            # A media-timeline head move rewrites META#CORE every minute on a live
            # source and changes nothing a segment document carries. A filter cannot
            # compare images; this can.
            return None
        return StreamTrigger(kind="asset", tenant_id=tenant_id, asset_ids=(asset_id,))

    return None


#: META#CORE attributes a segment document denormalises (`_asset_facets_and_access`)
#: or depends on for its times (the media timeline's start). A change to anything
#: else on the row — the head, the window cursor, counters — re-indexes nothing.
_DENORMALISED_CORE_ATTRIBUTES: tuple[str, ...] = (
    "asset_type",
    "status",
    "title",
    "projects",
    "collection_items",
)


def _denormalised_columns_changed(dynamo: dict) -> bool:
    """Whether a META#CORE MODIFY touched anything the segment documents carry.

    True when either image is missing (nothing to compare against; redundant work
    is the safer failure), on an INSERT (no old image), and whenever one of the
    denormalised attributes or the timeline's ``start`` differs between images.
    """
    new_image = dynamo.get("NewImage")
    old_image = dynamo.get("OldImage")
    if new_image is None or old_image is None:
        return True
    for attribute in _DENORMALISED_CORE_ATTRIBUTES:
        if new_image.get(attribute) != old_image.get(attribute):
            return True
    return _timeline_start(new_image) != _timeline_start(old_image)


def _timeline_start(image: dict) -> object:
    timeline = (image.get("media_timeline") or {}).get("M") or {}
    return timeline.get("start")


def _payload_of(row: dict) -> dict:
    """The segment's schema-validated payload (flat)."""
    return row.get("payload") or {}


def _build_document(
    *,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    chunk_start: int,
    rev: int,
    row: dict,
    asset_facets: dict[str, Any],
    access: dict[str, Any],
    indexed_at: str,
    version_provenance: dict | None = None,
    entity_links: EntityLinks | None = None,
    evidence: list[dict] | None = None,
) -> dict:
    """Project one retrieval unit of a chunk into a search document."""
    payload = _payload_of(row)

    # Display columns, mirrored from the payload for lane-agnostic readers (result
    # list, moment merge, rerank spine). Not a query surface — see models.py.
    display = {key: payload.get(key) for key in DISPLAY_FIELDS if payload.get(key) is not None}

    # The WHOLE validated payload rides ``metadata.{namespace}`` — the path the lane's
    # block mapping was generated for and the only path a query addresses.
    # ``timerange`` is platform-injected and already projected as time_range /
    # start_ms / end_ms, so it is the one key not repeated here.
    lane_payload = {key: value for key, value in payload.items() if key != "timerange"}

    doc = SegmentIndexDocument(
        tenant_id=tenant_id,
        asset_id=asset_id,
        segment_id=row.get("segment_id", ""),
        namespace=namespace,
        chunk_start_ms=chunk_start,
        chunk_rev=rev,
        mount_path=row.get("mount_path"),
        relationship_id=row.get("relationship_id"),
        # Every row from this writer is a segment. The grain it was emitted at is a
        # property of the namespace's granularity policy, recorded in `granularity`,
        # not a separate kind — so a stored discriminator is not read back here.
        document_kind=DOCUMENT_KIND_SEGMENT,
        source_segment_ids=row.get("source_segment_ids"),
        granularity=row.get("granularity"),
        phrase_text=row.get("phrase_text"),
        members=row.get("members"),
        start_ms=row.get("start_ms"),
        end_ms=row.get("end_ms"),
        time_range=row.get("time_range") or payload.get("timerange"),
        asset_type=asset_facets.get("asset_type"),
        status=asset_facets.get("status"),
        asset_doc_seq=asset_facets.get("doc_seq"),
        asset_title=asset_facets.get("title"),
        **(entity_links or EMPTY_LINKS).document_fields(),
        **evidence_fields(evidence or []),
        metadata={namespace: lane_payload} if lane_payload else {},
        access=access,
        collection_ids=list(asset_facets.get("collection_ids") or []),
        # Row facts plus a projection of the VERSION's provenance stamp (one stamp per
        # lane version; rows reference it). Flat keywords so a reader can filter on
        # the prompt/model/pipeline — by id or by the name it had at write time.
        provenance={
            **{
                key: row[key]
                for key in ("created_by", "created_by_type", "created_at", "produced_by")
                if row.get(key) is not None
            },
            **search_projection(version_provenance),
        },
        indexed_at=indexed_at,
        # The SAME id the gateway writes the document under, so the tiebreak field and
        # the document identity cannot drift apart.
        doc_id=search_gateway.doc_id(
            tenant_id,
            asset_id,
            namespace,
            chunk_start,
            row.get("segment_id", ""),
            row.get("mount_path"),
            row.get("relationship_id"),
        ),
        **display,
    )
    return {k: v for k, v in asdict(doc).items() if v is not None}


def _current_doc_seq(tenant_id: str, asset_id: str) -> int | None:
    """The asset's search sequence, read (not allocated) for the segment documents."""
    reader = getattr(_repository, "current_doc_seq", None)
    if not callable(reader):
        return None
    try:
        return reader(tenant_id, asset_id)
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not read the asset doc_seq for segment indexing",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return None


def _asset_facets_and_access(tenant_id: str, asset_id: str) -> tuple[dict, dict]:
    """Denormalised asset columns + the access envelope for the segment documents.

    A missing asset is not an error here: segments are indexed off a metadata
    event, and the asset row read is a best-effort enrichment. Failing the whole
    batch because a facet is unavailable would block the segment content that IS
    available.
    """
    try:
        core = _repository.find_meta_core(tenant_id, asset_id) or {}
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not read asset facets for segment indexing",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        core = {}

    facets = {
        "asset_type": core.get("asset_type"),
        "status": core.get("status"),
        "title": core.get("title"),
        "doc_seq": _current_doc_seq(tenant_id, asset_id),
        # The collections holding the asset or any of its segments, so a moment is
        # found in a collection its asset (or the moment itself) belongs to.
        "collection_ids": collection_ids_of(core.get(ITEMS_ATTRIBUTE)),
    }
    # The access envelope mirrors the asset's, because a segment is never more
    # visible than the asset that carries it.
    #
    # Keyed as the MAPPING declares (`project_ids` /
    # `classification`), not as the row happens to name things. This previously wrote
    # `{tenant_id, asset_id, status, sensitivity}` — four keys the projection does not
    # declare — and because the projection root is `dynamic: false` every one of them
    # landed in `_source` unindexed. The envelope existed on the document, was
    # unqueryable on every dimension, and looked populated to anyone reading a hit.
    # `tenant_id`/`asset_id`/`status` are top-level mapped fields on the document
    # already, so duplicating them inside `access` was redundant as well as unmapped.
    access = build_access_envelope(projects=core.get("projects"))
    return facets, access


def _relative_rows(chunk_rows: dict[str, dict], origin_ns: int | None) -> list[dict]:
    """A chunk's rows as the unit builder and the documents want them: ``segment_id`` on
    the row and times RELATIVE to the asset's timeline (the lane stores absolute ms)."""
    origin = 0 if origin_ns is None else ns_to_ms(origin_ns)
    out = []
    for sid, row in chunk_rows.items():
        payload = row.get("payload") or {}
        start, end = int(row["start_ms"]) - origin, int(row["end_ms"]) - origin
        out.append(
            {
                **row,
                "segment_id": sid,
                "start_ms": start,
                "end_ms": end,
                # The writer's OTIO range when it sent one (relative seconds, as the
                # unit builder reads it); else one made from the stored times.
                "time_range": payload.get("timerange")
                or {
                    "start_time": {"value": start / 1000.0, "rate": 1.0},
                    "duration": {"value": (end - start) / 1000.0, "rate": 1.0},
                },
                "created_by_run_id": row.get("run_id"),
                "version": row.get("ver"),
            }
        )
    out.sort(key=lambda r: (r["start_ms"], r["segment_id"]))
    return out


def index_chunk(tenant_id: str, asset_id: str, namespace: str, chunk: int) -> int:
    """(Re)project one chunk of one lane. Returns the number of documents written.

    Reads the lane's ``STATE`` (geometry, policy, purge) and the chunk item — never the
    lane — and writes the chunk's units in one bulk call versioned by the chunk's
    ``rev``, then deletes the chunk's documents that are not among them (a unit that
    coalesced differently, a row that was replaced). Write-then-delete, so a search
    during the window sees the new content rather than a hole.

    Raises:
        NamespaceEligibilityUnknown: When the registry projection has never heard of
            ``namespace``. Deliberately fatal for this record so it retries and
            alarms — guessing would be silently wrong for the whole lane.
    """
    entry = _eligibility(tenant_id).get(namespace)
    if entry is None:
        raise NamespaceEligibilityUnknown(
            f"no eligibility record for namespace {namespace!r}; refusing to guess "
            "whether its segments belong in the index"
        )
    if not entry.is_indexed:
        # WITHDRAW rather than skip: a lane that is not indexed must own no documents.
        removed = search_gateway.delete_lane_documents(tenant_id, asset_id, namespace)
        logger.info(
            "Namespace is not indexed; withdrew its segment documents",
            extra={
                "namespace": namespace,
                "asset_id": asset_id,
                "reason": entry.why_not_indexed(),
                "deleted": removed,
            },
        )
        return 0

    state = _lanes.get_state(tenant_id, asset_id, namespace)
    if state is None or state.purged_at:
        removed = search_gateway.delete_lane_documents(tenant_id, asset_id, namespace)
        logger.info(
            "Lane is gone or purged; withdrew its segment documents",
            extra={"asset_id": asset_id, "namespace": namespace, "deleted": removed},
        )
        return 0
    chunk_start = 0 if state.chunk_ms is None else chunk_start_ms(chunk, state.chunk_ms)
    origin = 0 if state.origin_ns is None else ns_to_ms(state.origin_ns)
    chunk_start_rel = chunk_start - origin if state.chunk_ms is not None else 0

    current = _lanes.read_chunks(tenant_id, asset_id, namespace, [chunk], consistent=True)[chunk]
    if not current.exists:
        # Expired (TTL) or never written: whatever the index holds for it goes.
        removed = search_gateway.delete_chunk_documents(
            tenant_id, asset_id, namespace, chunk_start_rel
        )
        logger.info(
            "Chunk is gone; withdrew its segment documents",
            extra={
                "asset_id": asset_id,
                "namespace": namespace,
                "chunk": chunk,
                "deleted": removed,
            },
        )
        return 0

    rows = _relative_rows(current.rows, state.origin_ns)
    policy = state.granularity
    try:
        units = build_units(rows, policy if isinstance(policy, dict) else None)
    except GranularityPolicyUnusable:
        # A policy that cannot drive the builder would otherwise take the lane out of
        # search entirely. Fall back to source grain and say so.
        logger.exception(
            "Granularity policy is unusable; indexing the chunk at source grain",
            extra={"asset_id": asset_id, "namespace": namespace, "chunk": chunk},
        )
        units = build_units(rows, None)

    facets, access = _asset_facets_and_access(tenant_id, asset_id)
    links = _entity_links(tenant_id, asset_id)
    context = _evidence_context(tenant_id, asset_id, links)
    pattern = context.name_pattern()
    indexed_at = datetime.now(UTC).isoformat()
    docs = [
        _build_document(
            tenant_id=tenant_id,
            asset_id=asset_id,
            namespace=namespace,
            chunk_start=chunk_start_rel,
            rev=current.rev,
            row=unit,
            asset_facets=facets,
            # Per-row provenance (the writer, the run) rides each unit; the lane's
            # version records carry the full stamp (task 3.6 joins them).
            version_provenance=None,
            access=access,
            indexed_at=indexed_at,
            entity_links=links,
            evidence=segment_evidence(
                start_ms=unit.get("start_ms"),
                end_ms=unit.get("end_ms"),
                payload=_payload_of(unit),
                namespace=namespace,
                context=context,
                name_pattern=pattern,
            ),
        )
        for unit in units
    ]

    written = search_gateway.bulk_index_segments(docs)
    search_gateway.delete_chunk_documents(
        tenant_id,
        asset_id,
        namespace,
        chunk_start_rel,
        keep_ids={d["doc_id"] for d in docs},
    )
    logger.info(
        "Indexed a lane chunk",
        extra={
            "asset_id": asset_id,
            "namespace": namespace,
            "chunk": chunk,
            "rev": current.rev,
            "documents": written,
        },
    )
    return written


def _entity_links(tenant_id: str, asset_id: str) -> EntityLinks:
    """The asset's entity links, resolved once per lane — a best-effort enrichment.

    Like the asset facets: a failed read must not take the lane out of search, so it logs
    and indexes the segments with no links rather than failing the batch.
    """
    try:
        return entity_links_for_asset(tenant_id, asset_id)
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not read entity links for segment indexing",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return EMPTY_LINKS


def _evidence_context(tenant_id: str, asset_id: str, links: EntityLinks) -> EvidenceContext:
    """The asset's segment-evidence context, once per asset per invocation.

    Best effort like the links: a failed read indexes the segments with no
    per-segment evidence rather than taking the lane out of search.
    """
    key = (tenant_id, asset_id)
    if key in _batch_evidence:
        return _batch_evidence[key]
    try:
        context = evidence_context_for_asset(tenant_id, asset_id, links)
    except Exception as exc:  # noqa: BLE001 — enrichment must not fail indexing
        logger.warning(
            "Could not read segment evidence for indexing",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        context = EMPTY_CONTEXT
    _batch_evidence[key] = context
    return context


def refresh_segment_evidence(tenant_id: str, asset_id: str, links: EntityLinks) -> int:
    """Recompute every segment document's entity evidence for one asset, in place.

    Evidence differs per segment, so it cannot ride ``update_asset_segments``. The
    documents already hold each lane payload and time range, so they are read back from
    the index rather than re-reading every lane from the segments table. Returns the
    number of documents updated.
    """
    context = evidence_context_for_asset(tenant_id, asset_id, links)
    _batch_evidence[(tenant_id, asset_id)] = context
    pattern = context.name_pattern()
    updates = [
        (
            view["id"],
            evidence_fields(
                segment_evidence(
                    start_ms=view.get("start_ms"),
                    end_ms=view.get("end_ms"),
                    payload=view.get("payload") or {},
                    namespace=view.get("namespace") or "",
                    context=context,
                    name_pattern=pattern,
                )
            ),
        )
        for view in search_gateway.asset_segment_views(tenant_id, asset_id)
        if view.get("id")
    ]
    return search_gateway.update_segment_fields(tenant_id, updates)


def refresh_entity_links(tenant_id: str, asset_id: str) -> int:
    """Rewrite the entity-link fields on every segment document of one asset, in place.

    The unit of work for a link change (0 freshness). Links are a property
    of the ASSET, so re-reading every lane's rows to change four fields would be the wrong
    cost; an `update_by_query` over the asset's segment documents is. Returns the number of
    documents touched.
    """
    # Once per asset per invocation. Every event in a batch was published after its write,
    # so the first refresh already reads the graph every later event in the batch names;
    # a pipeline that writes fifty edges for one asset would otherwise rewrite each of its
    # segment documents fifty times.
    unit = ("entity-links", tenant_id, asset_id)
    if unit in _batch_done:
        return 0
    _batch_done.add(unit)
    links = entity_links_for_asset(tenant_id, asset_id)
    touched = search_gateway.update_asset_segments(tenant_id, asset_id, links.document_fields())
    refresh_segment_evidence(tenant_id, asset_id, links)
    return touched


#: Entity-service events after which an asset's segment documents carry stale entity ids
#: (0 freshness). Mirrors `index_assets.logic._ENTITY_GRAPH_EVENTS`.
_ENTITY_GRAPH_EVENTS = frozenset(
    {
        "RelationshipCreated",
        "RelationshipDeleted",
        "EntityMerged",
        "EntityDeleted",
        "EntityTrashed",
        "EntityRestored",
        "EntityPurging",
        "EntityUpdated",
        "EntityCreated",
    }
)
#: An operator request to rebuild ONE asset's segment documents from the segments table —
#: the refill path after a ``SEGMENT_REVISION`` bump (the projection is otherwise only fed by
#: the table's stream, which a new revision cannot replay). Delivered on this function's SQS
#: queue directly, never published on the bus.
SEGMENTS_REINDEX_REQUESTED = "SegmentsReindexRequested"
_ASSET_LINK_EVENTS = frozenset({"AssetRelationshipCreated", "RelationshipDeleted"})


def _entity_endpoints(detail_type: str, detail: dict) -> list[str]:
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
    return [
        str(detail.get(key) or "")
        for key, kind in (("source_id", "source_type"), ("target_id", "target_type"))
        if detail.get(key) and str(detail.get(kind) or "") != "asset"
    ]


def process_entity_link_event(tenant_id: str, detail_type: str, detail: dict) -> int:
    """Refresh the entity-link fields on every segment document an entity event touches.

    The segment projection is otherwise stream-driven off the ASSETS table, which never
    sees an entity edge. This is the one path by which "the interview gained a topic" or
    "this person was merged" reaches the moments. An asset-sourced event names its asset;
    an entity-graph event is fanned out through the reverse rows exactly as the asset
    indexer does, so the two projections refresh the same set. Returns documents touched.
    """
    if detail_type == SEGMENTS_REINDEX_REQUESTED:
        asset = str(detail.get("asset_id") or "")
        return reindex_asset(tenant_id, asset) if asset else 0
    assets: set[str] = set()
    asset_id = detail.get("asset_id") or ""
    if not asset_id and str(detail.get("source_type") or "") == "asset":
        asset_id = detail.get("source_id") or ""
    if asset_id:
        assets.add(str(asset_id))
    elif detail_type in _ENTITY_GRAPH_EVENTS:
        for entity_id in _entity_endpoints(detail_type, detail):
            if entity_id:
                assets.update(assets_linked_to_entity(tenant_id, entity_id))
    touched = 0
    for aid in sorted(assets):
        touched += refresh_entity_links(tenant_id, aid)
    logger.info(
        "Refreshed segment entity links after an entity event",
        extra={"detail_type": detail_type, "assets": len(assets), "documents": touched},
    )
    return touched


def reindex_asset(tenant_id: str, asset_id: str) -> int:
    """Re-project every lane of one asset, chunk by chunk.

    The refill path after a ``SEGMENT_REVISION`` bump (``SegmentsReindexRequested``).
    Reads the lane directory so only lanes the asset actually has are touched, and
    reuses :func:`index_chunk` (via :func:`reindex_lane_range`) so the eligibility,
    purge and granularity rules stay in exactly one place. Bounded by each lane's own
    extent, floor to head.
    """
    try:
        lanes = _lanes.list_lanes(tenant_id, asset_id) or []
    except Exception as exc:  # noqa: BLE001 — a refill must not poison the batch
        logger.warning(
            "Could not list segment lanes for a reindex",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return 0

    written = 0
    for lane in lanes:
        namespace = str((lane or {}).get("namespace") or "")
        if not namespace:
            continue
        state = _lanes.get_state(tenant_id, asset_id, namespace)
        if state is None or state.purged_at:
            continue
        floor = 0 if state.origin_ns is None else ns_to_ms(state.origin_ns)
        written += reindex_lane_range(
            tenant_id, asset_id, namespace, floor, max(state.head_ms, floor) + 1
        )
    logger.info(
        "Reindexed every lane of an asset",
        extra={"asset_id": asset_id, "lanes": len(lanes), "documents": written},
    )
    return written


def propagate_asset_fields(tenant_id: str, asset_id: str) -> int:
    """A denormalised facet or the access envelope changed: update every segment
    document of the asset in place. No lane is read."""
    facets, access = _asset_facets_and_access(tenant_id, asset_id)
    fields = {
        "asset_type": facets.get("asset_type"),
        "status": facets.get("status"),
        "asset_title": facets.get("title"),
        "collection_ids": facets.get("collection_ids") or [],
        "access": access,
    }
    updated = search_gateway.update_asset_fields(tenant_id, asset_id, fields)
    logger.info(
        "Refreshed segment documents after an asset-level change",
        extra={"asset_id": asset_id, "documents": updated},
    )
    return updated


def reindex_lane_range(
    tenant_id: str, asset_id: str, namespace: str, start_ms: int, end_ms: int
) -> int:
    """Operator path (runbook, task 3.7): re-project the chunks of one lane that meet an
    absolute range. Bounded by the range, never the lane."""
    state = _lanes.get_state(tenant_id, asset_id, namespace)
    if state is None:
        return search_gateway.delete_lane_documents(tenant_id, asset_id, namespace)
    return sum(
        index_chunk(tenant_id, asset_id, namespace, c) for c in state.chunks_for(start_ms, end_ms)
    )


#: Units of work already done in the CURRENT invocation. Six 10 s windows of one
#: 60 s chunk, or a write and its summary refresh, arrive as several records of one
#: chunk in one batch; without this each would re-project the same chunk.
#:
#: Deliberately per-invocation: persisting it across batches would drop a genuine
#: later change to the same lane.
_batch_done: set[tuple[str, ...]] = set()

#: Namespace eligibility, cached for the CURRENT invocation only, per tenant.
#:
#: Per-invocation rather than TTL'd: ``reindex_asset`` calls ``index_chunk``
#: once per lane on the asset, so an uncached read would be one Query per lane for
#: a projection that cannot change mid-batch. A TTL would instead let a lane that
#: was just published stay unindexed for the length of the horizon, and "the lane
#: exists but search has not noticed yet" is precisely the silent staleness this
#: phase removes.
_batch_eligibility: dict[str, NamespaceEligibilityProjection] = {}


#: Segment-evidence context per ``(tenant, asset)`` for the CURRENT invocation, so
#: ``reindex_asset`` reads it once rather than once per lane. Same lifetime as above.
_batch_evidence: dict[tuple[str, str], EvidenceContext] = {}


def begin_batch() -> None:
    """Reset the per-invocation caches. Called once per Lambda invocation."""
    _batch_done.clear()
    _batch_eligibility.clear()
    _batch_evidence.clear()


def _eligibility(tenant_id: str) -> NamespaceEligibilityProjection:
    """The tenant's namespace eligibility projection, read at most once per batch."""
    cached = _batch_eligibility.get(tenant_id)
    if cached is None:
        cached = load_eligibility(_repository.list_namespace_eligibility(tenant_id))
        _batch_eligibility[tenant_id] = cached
    return cached


def process_stream_record(record: dict) -> None:
    """Route one DynamoDB stream record to the segment projection.

    The whole trigger decision lives in :func:`classify_stream_record`; this only
    dispatches. A record that classifies to nothing is dropped silently rather
    than logged per-record — the ESM filters mean most noise never arrives, and
    logging every uninteresting row on a busy table is its own outage.

    Deduplicates by UNIT OF WORK within the invocation, not by record: several
    records routinely describe the same lane or asset, and each unit is a full
    re-projection.
    """
    trigger = classify_stream_record(record)
    if trigger is None:
        return

    fingerprint = (
        trigger.kind,
        trigger.tenant_id,
        *trigger.asset_ids,
        trigger.namespace or "",
        -1 if trigger.chunk is None else trigger.chunk,
    )
    if fingerprint in _batch_done:
        return
    _batch_done.add(fingerprint)

    if trigger.kind == "chunk" and trigger.namespace and trigger.chunk is not None:
        # A REMOVE (TTL expiry) and a change both re-read the chunk: the read decides
        # between re-projection and withdrawal, so a REMOVE racing a rewrite cannot
        # withdraw a chunk that has content again.
        index_chunk(trigger.tenant_id, trigger.asset_ids[0], trigger.namespace, trigger.chunk)
        return

    if trigger.kind == "lane_purged" and trigger.namespace:
        search_gateway.delete_lane_documents(
            trigger.tenant_id, trigger.asset_ids[0], trigger.namespace
        )
        return

    if trigger.kind == "delete":
        for asset_id in trigger.asset_ids:
            removed = search_gateway.delete_asset_segments(trigger.tenant_id, asset_id)
            logger.info(
                "Removed segment documents for a deleted asset",
                extra={"asset_id": asset_id, "deleted": removed},
            )
        return

    # An asset-level change names no lane: every document of the asset is updated in
    # place.
    for asset_id in trigger.asset_ids:
        propagate_asset_fields(trigger.tenant_id, asset_id)
