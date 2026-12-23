"""Business logic for the entity indexer — route Entity events to OpenSearch.

Every event is reconciled against the authoritative ``CORE`` row, never trusted by
name (``domain.events.projection_state``):

* live entity → the full document;
* **Trash** (``status = deleted``) → a MINIMAL document (name, type, ``status``,
  ``deleted_at``, ``purge_at``, ``created_by``; no embedding) so Trash can be listed and
  searched, while default browse and search exclude it;
* ``purging`` or ``CORE`` absent → the document is DELETED, and a late event cannot
  recreate it, because the row is read after the event arrives.

``EntityDeleted`` stays the projection-removal trigger (owner decision): it is
committed with every Trash and published again by the purge. ``EntityTrashed`` and
``EntityRestored`` reconcile through the same path, so any arrival order converges.

`EntityMerged` → **re-index BOTH sides**. It used to delete the merged entity's
doc, which made ``lifecycleState: merged`` unqueryable: the merge route records the
loser as merged precisely so any id ever handed out still resolves and so an
operator can ask "what was merged into this?", and a deleted document can never
answer either question. The row survives in DynamoDB, so
deleting the projection only desynchronised the two. The canonical side is
re-indexed too, because a merge changes what that entity represents and nothing
else emits an event for it.
"""

from dataclasses import asdict
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from domain.events import (
    PROJECTION_GONE,
    PROJECTION_LIVE,
    PROJECTION_TRASHED,
    projection_state,
)
from domain.metadata_fields import index_rows, sort_key
from domain.read_plane import resolve_binding
from domain.schema_events import namespace_for_type_slug
from infra.repositories import EntityRepository, entity_type_partition_order

from shared_utilities.content_indexes import DocumentKind
from shared_utilities.document_events import (
    document_deleted,
    document_indexed,
    publish_document_events,
)
from shared_utilities.loose_index import index_namespace_value
from shared_utilities.tenant_index import is_index_not_found

try:
    import search_gateway  # Lambda runtime: the worker directory is the import root

    from models import EntityIndexDocument
except ModuleNotFoundError:  # tests import as a package (backend/src/entities on path)
    from workers.index_entities import search_gateway
    from workers.index_entities.models import EntityIndexDocument

logger = Logger()

_repository = EntityRepository()

#: Events that mean "stop projecting this entity". They are still reconciled against
#: CORE (a restore racing the event wins), but they never need the type catalog read.
_DELETE_EVENTS = frozenset({"EntityDeleted", "EntityTrashed", "EntityPurging", "EntityPurged"})

#: Metadata events: the entity's field values changed, so `metadata_fields` must too.
_METADATA_EVENTS = frozenset({"EntityMetadataUpdated", "MetadataAliasUpdated"})


#: Per-INVOCATION memo of ``(tenant_id, slug) → type catalog row``, cleared by
#: :func:`reset_caches` at the start of every handler invocation.
#:
#: The handler is an SQS ``BatchProcessor``, so one invocation processes many records —
#: usually many events for the SAME tenant. Without this, each event paid its own catalog
#: Query (two, counting the SYSTEM partition), so a batch of ten multiplied a two-Query
#: cost into twenty for an identical answer.
#:
#: Deliberately NOT persisted across invocations even though the Lambda container would
#: allow it: the row changes on a schema publish, and a cache living as long as
#: a warm container would serve stale key art or fields for an unbounded, invisible period.
#: One invocation is a bound short enough to reason about.
_TYPE_ROW_MEMO: dict[tuple[str, str], dict | None] = {}


def reset_caches() -> None:
    """Drop per-invocation memos. Called by the handler before processing a batch."""
    _TYPE_ROW_MEMO.clear()


def _type_row_for(tenant_id: str, slug: str) -> dict | None:
    """The type's catalog row, memoized for this invocation.

    Partition precedence (tenant rows win over SYSTEM on a slug collision)
    comes from ``entity_type_partition_order`` — the same single rule
    ``get_entity_type_by_slug`` and the read-time resolver use.
    """
    memo_key = (tenant_id, slug)
    if memo_key in _TYPE_ROW_MEMO:
        return _TYPE_ROW_MEMO[memo_key]
    resolved: dict | None = None
    for partition in entity_type_partition_order(tenant_id):
        for row in _repository.list_entity_types(partition):
            if row.get("entity_type_id") == slug:
                resolved = row
                break
        if resolved is not None:
            break
    _TYPE_ROW_MEMO[memo_key] = resolved
    return resolved


def _thumbnail_field_for(tenant_id: str, slug: str) -> str | None:
    """The type's Presentation ``thumbnail_field``, memoized for this invocation."""
    row = _type_row_for(tenant_id, slug)
    return (row or {}).get("thumbnail_field") or None


def _metadata_field_rows(item: dict) -> list[dict]:
    """The entity type's own metadata fields as ``metadata_fields`` rows.

    Not best-effort, unlike key art. A catalog read failure raises, so the SQS record is
    retried: indexing empty rows would drop the entity from every field filter, sort and
    count until some later write happened to reindex it, and nothing would say so. A type
    with no catalog row (or no namespace) genuinely has no fields and indexes none.
    """
    tenant_id = item.get("tenant_id") or ""
    slug = item.get("entity_type_id") or ""
    if not tenant_id or not slug:
        return []
    namespace = (_type_row_for(tenant_id, slug) or {}).get("source_schema_id")
    return index_rows(item.get("metadata"), namespace)


def _metadata_paths(item: dict) -> dict:
    """The entity's value as the content index receives it: ``{ns: named keys + _loose}``.

    The namespace is the type's block namespace (``entity.{slug}``) and the value is the sub-document
    the governed metadata route keys by the block id. Named keys that fit their declared type stay;
    loose keys land in ``_loose`` only when the type is open and its switch is on
    (``shared_utilities.loose_index``). A type whose row carries no field summary (unknown, never
    "no fields") indexes nothing here rather than guessing which keys are loose.
    """
    tenant_id = item.get("tenant_id") or ""
    slug = item.get("entity_type_id") or ""
    if not tenant_id or not slug:
        return {}
    row = _type_row_for(tenant_id, slug) or {}
    summary = row.get("fields")
    metadata = item.get("metadata")
    schema_id = row.get("source_schema_id")
    if not isinstance(summary, list) or not isinstance(metadata, dict) or not schema_id:
        return {}
    field_types = {
        str(entry["name"]): str(entry.get("type") or "")
        for entry in summary
        if isinstance(entry, dict) and entry.get("name")
    }
    value = index_namespace_value(
        metadata.get(schema_id),
        field_types,
        open=bool(row.get("open")),
        loose_blob_index=bool(row.get("loose_blob_index")),
    )
    return {namespace_for_type_slug(slug, "entity"): value} if value else {}


def _key_art_thumbnail(item: dict) -> str | None:
    """Resolve the type's Presentation ``thumbnail_field`` against this entity.

    Denormalized into the index because the read-time resolver needs ``metadata`` to
    walk the binding and the index document does not carry it — so without this,
    search-mode (``?q=``) list responses could never resolve explicit key art and the
    same entity showed a curator's choice while browsing and the primary asset's
    thumbnail while searching.

    Best-effort: a catalog read failure must not fail the reindex, because a missing
    key art degrades to the primary asset's thumbnail and then to a monogram, whereas
    a failed reindex leaves the entity unsearchable.
    """
    tenant_id = item.get("tenant_id") or ""
    slug = item.get("entity_type_id") or ""
    if not tenant_id or not slug:
        return None
    try:
        field_path = _thumbnail_field_for(tenant_id, slug)
        if not field_path:
            return None
        value = resolve_binding(item, field_path)
        return value.strip() if isinstance(value, str) and value.strip() else None
    except Exception:  # noqa: BLE001 — see the docstring: never fail a reindex for this
        logger.warning(
            "key-art resolution failed during indexing",
            extra={"tenant_id": tenant_id, "entity_type_id": slug},
            exc_info=True,
        )
    return None


#: The values ``analysisStatus`` may take (interview-entity-type 2.0.0). Anything else
#: is not projected: the field is a closed facet, and a stray value would be a bucket
#: no badge or filter can name.
_ANALYSIS_STATUSES = frozenset({"live", "final"})


def _analysis_status(item: dict) -> str | None:
    """The entity's ``analysisStatus`` metadata, when it is ``live`` or ``final``.

    Read from any schema-keyed sub-document the governed metadata route writes
    (``{schema_id: {...}}``) first, then from the flat metadata a pipeline mints with.
    The governed write is the later one: a live interview is minted flat with
    ``analysisStatus: live`` (never rewritten) and closed through the governed route, so
    reading flat first kept every closed ``on_open`` interview ``live`` (found on
    a test deployment). ``None`` for every entity that is not a live-built interview.
    """
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        return None
    candidates = [
        value.get("analysisStatus") for value in metadata.values() if isinstance(value, dict)
    ]
    candidates.append(metadata.get("analysisStatus"))
    for value in candidates:
        if isinstance(value, str) and value.strip() in _ANALYSIS_STATUSES:
            return value.strip()
    return None


def _build_doc(item: dict, collection_ids: list[str] | None = None) -> dict:
    """Build the OpenSearch document from a DynamoDB entity item."""
    external_ids = item.get("external_ids")
    if not isinstance(external_ids, dict):
        external_ids = {}
    confidence = item.get("confidence")
    doc = EntityIndexDocument(
        entity_id=item.get("entity_id", ""),
        tenant_id=item.get("tenant_id", ""),
        entity_type_id=item.get("entity_type_id", ""),
        name=item.get("name", ""),
        name_sort=sort_key(item.get("name") or ""),
        aliases=list(item.get("aliases") or []),
        collection_ids=list(collection_ids or []),
        external_ids=external_ids,
        external_id_values=[f"{key}:{value}" for key, value in external_ids.items()],
        status=item.get("status", "active"),
        created_by=item.get("created_by"),
        deleted_at=item.get("deleted_at"),
        purge_at=item.get("purge_at"),
        origin=item.get("origin"),
        identity_kind=item.get("identity_kind"),
        lifecycle_state=item.get("lifecycle_state"),
        verification_state=item.get("verification_state"),
        merged_into=item.get("merged_into"),
        analysis_status=_analysis_status(item),
        primary_asset_id=item.get("primary_asset_id"),
        key_art_thumbnail=_key_art_thumbnail(item),
        metadata_fields=_metadata_field_rows(item),
        metadata=_metadata_paths(item),
        confidence=float(confidence) if confidence is not None else None,
        # Counts are read live from the link indexes by the list and detail
        # routes; a value stored here would go stale on every link.
        asset_count=0,
        relationship_count=0,
        created_at=item.get("created_at", ""),
        updated_at=item.get("updated_at", ""),
        indexed_at=datetime.now(UTC).isoformat(),
    )
    return asdict(doc)


def _build_trash_doc(item: dict) -> dict:
    """The minimal document a trashed entity keeps in search.

    Name and type so Trash can be searched by name; ``status``, ``deleted_at`` and
    ``purge_at`` so Trash can be ordered and the default queries can exclude it. No
    aliases, external ids, key art, counts or embedding: nothing a browse needs, and
    nothing to leak from an entity the user removed.
    """
    doc = EntityIndexDocument(
        entity_id=item.get("entity_id", ""),
        tenant_id=item.get("tenant_id", ""),
        entity_type_id=item.get("entity_type_id", ""),
        name=item.get("name", ""),
        name_sort=sort_key(item.get("name") or ""),
        status="deleted",
        created_by=item.get("created_by"),
        deleted_at=item.get("deleted_at"),
        purge_at=item.get("purge_at"),
        created_at=item.get("created_at", ""),
        updated_at=item.get("updated_at", ""),
        indexed_at=datetime.now(UTC).isoformat(),
    )
    return asdict(doc)


def process_event(event_id: str, tenant_id: str, detail_type: str, detail: dict) -> None:
    """Route an entity event to the appropriate OpenSearch operation."""
    # EntityMerged carries both sides. Re-index each from its authoritative row:
    # the loser now reads lifecycleState=merged + mergedInto (excluded from default
    # search, findable under an explicit lifecycle filter), and the survivor may
    # have absorbed aliases. Deleting either doc is what broke merge visibility.
    if detail_type == "EntityMerged":
        for side in ("merged_entity_id", "canonical_entity_id"):
            entity_id = detail.get(side) or ""
            if entity_id:
                _reindex(tenant_id, entity_id)
        return

    # An open-identity link's description changed in place. It names
    # no ``entity_id``; re-index its entity endpoints so their documents' updated
    # state follows the edge. An asset source has no entity document.
    if detail_type == "RelationshipUpdated":
        endpoints = [detail.get("target_id") or ""]
        if str(detail.get("source_type") or "") != "asset":
            endpoints.append(detail.get("source_id") or "")
        for endpoint in endpoints:
            if endpoint:
                _reindex(tenant_id, endpoint)
        return

    if detail_type in _METADATA_EVENTS:
        # A metadata write or alias move changes the type's field values, which the
        # document carries as `metadata_fields`. These events name the entity as
        # `resource_id` (contracts/events/entity-metadata-updated, metadata-alias-updated),
        # and only the entity scope is this index's.
        if (detail.get("scope") or "entity") != "entity":
            return
        entity_id = detail.get("entity_id") or detail.get("resource_id") or ""
    else:
        entity_id = detail.get("entity_id") or ""
    if not entity_id:
        raise ValueError(f"Missing entity_id in event {event_id}")

    logger.info(
        "Processing entity index event",
        extra={"event_id": event_id, "detail_type": detail_type, "entity_id": entity_id},
    )

    if detail_type == "EntityPurged":
        # The purge removed CORE itself; there is nothing left to reconcile against.
        _delete_document(
            tenant_id, entity_id, (_repository.current_doc_seq(tenant_id, entity_id) or 0) + 1
        )
        return

    # Every other event, deletes included, is reconciled from the authoritative row, so
    # a restore that raced a delete event wins, and a late update cannot resurrect a
    # purging entity.
    _reindex(tenant_id, entity_id)


def _reindex(tenant_id: str, entity_id: str) -> None:
    """Project one entity from its authoritative DynamoDB row.

    ``CORE`` absent or ``purging`` removes the document; Trash writes the minimal one.
    """
    # Allocated BEFORE the source is read, so of two overlapping rebuilds the one that
    # read later always carries the higher ``doc_seq`` and wins in OpenSearch.
    doc_seq = _repository.next_doc_seq(tenant_id, entity_id)
    item = _repository.get(tenant_id, entity_id, with_metadata=False)
    if projection_state(item) == PROJECTION_LIVE:
        # The full document needs the assembled metadata for key art. Re-reading also
        # re-checks the state, so a trash that landed in between is not indexed live.
        item = _repository.get(tenant_id, entity_id)
    state = projection_state(item)
    if state == PROJECTION_GONE:
        _delete_document(tenant_id, entity_id, doc_seq)
        if item is None:
            # No CORE row: a purged or erased entity must not keep the SEQ row allocated
            # above. (A purging entity still has its CORE and its purge removes the row.)
            _repository.discard_doc_seq(tenant_id, entity_id)
    elif state == PROJECTION_TRASHED:
        _index_document(tenant_id, entity_id, _build_trash_doc(item or {}), doc_seq)
    else:
        _index_document(
            tenant_id,
            entity_id,
            _build_doc(item or {}, _repository.collection_ids(tenant_id, entity_id)),
            doc_seq,
        )


def _index_document(tenant_id: str, entity_id: str, doc: dict, doc_seq: int) -> None:
    """Write the entity document and announce it (``DocumentIndexed``).

    A write the index refused as stale is not announced: a newer one already was.
    """
    try:
        indexed = search_gateway.index_entity(doc, doc_seq=doc_seq)
    except Exception as exc:  # noqa: BLE001 - re-raised unless the entity is gone too
        if is_index_not_found(exc) and (
            _repository.tenant_erasing(tenant_id)
            or _repository.get(tenant_id, entity_id, with_metadata=False) is None
        ):
            # The tenant's erasure removed the index and the entity's rows while this event
            # was in flight. Nothing is left to index: no park, no retry, no error.
            logger.info(
                "Index is gone and the tenant is erased or being erased; dropping the late index event",
                extra={"tenant_id": tenant_id, "entity_id": entity_id},
            )
            _repository.discard_doc_seq(tenant_id, entity_id)
            return
        raise
    if indexed:
        publish_document_events(
            [document_indexed(tenant_id, DocumentKind.ENTITY, entity_id, doc_seq)]
        )


def _delete_document(tenant_id: str, entity_id: str, doc_seq: int) -> None:
    """Delete the entity document and announce it (``DocumentDeleted``).

    The delete is by query with no version, as before: ``doc_seq`` orders the event, not
    the delete.
    """
    search_gateway.delete_entity(tenant_id, entity_id)
    publish_document_events([document_deleted(tenant_id, DocumentKind.ENTITY, entity_id, doc_seq)])
