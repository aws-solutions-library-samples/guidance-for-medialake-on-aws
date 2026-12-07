"""The segment indexer's writes: the tenant's ``assets`` index, kind ``segment``.

Every write goes through ``segments_{t}_write`` (``content_indexes.resolve_write_target``),
and every by-query call through ``content_indexes``, which adds the ``tenant_id`` and
``document_kind`` terms itself. That is what keeps a segment delete from reaching the
asset document: both kinds share one physical index, and the asset document carries the
same ``tenant_id`` and ``asset_id``.

Deletes are by QUERY, not by id, and chunk-local: production is one item per lane chunk,
so a re-projection of a chunk replaces that chunk's documents (``delete_chunk_documents``)
and a withdrawn lane goes whole (``delete_lane_documents``). Segment ids are
content-addressed, so a superseded projection's ids are not derivable from the event.

A write to a tenant whose index does not exist yet fails with ``index_not_found``; the
handler parks the message. Only the chunk and lane deletes refresh, so the next
projection of the same chunk sees them.
"""

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger()

FAMILY = Family.ASSETS
KIND = DocumentKind.SEGMENT


def _get_client():
    from opensearch_client import get_client

    return get_client()


def doc_id(
    tenant_id: str,
    asset_id: str,
    namespace: str,
    chunk_start_ms: int,
    segment_id: str,
    mount_path: str | None = None,
    relationship_id: str | None = None,
) -> str:
    """The projection key, flattened into a document id:
    ``tenant:asset:namespace[:mount_path][:relationship_id]:chunk_start_ms:segment_id``.

    The chunk, not a lane version, is in the key: production is one item per chunk and a
    write touches only its chunks, so a re-projection of chunk c replaces chunk c's
    documents and no other. ``segment_id`` is content-addressed (uuid5 over the payload),
    so it needs no revision component; the chunk's ``rev`` versions the document instead
    (``external_gte`` on the bulk write).

    ``mount_path`` and ``relationship_id`` are in the id as well as in the segment id's
    hash (story 3.1 / A1; story 3.2 / D23.11): a writer may carry an explicit id across
    lanes, and two edges of one asset may carry spans in one namespace, so the hash alone
    does not keep their documents apart.
    """
    parts = [tenant_id, asset_id, namespace]
    if mount_path:
        parts.append(mount_path)
    if relationship_id:
        parts.append(relationship_id)
    parts.append(str(int(chunk_start_ms)))
    parts.append(segment_id)
    return ":".join(parts)


def _lane_query(asset_id: str, namespace: str | None = None) -> list[dict]:
    """The asset (and lane) terms of a by-query call. ``content_indexes`` adds the tenant
    and ``document_kind`` terms, so a delete on the SHARED index cannot reach the asset
    document whatever fields it gains."""
    must: list[dict] = [{"term": {"asset_id": asset_id}}]
    if namespace is not None:
        must.append({"term": {"namespace": namespace}})
    return must


def bulk_index_segments(docs: list[dict]) -> int:
    """Index a chunk's documents, each versioned by the chunk's ``rev``
    (``external_gte``): two projections of one chunk racing can land in either order
    and the newer rev wins. Returns the count written (a conflict on a stale rev is
    not an error — it means the newer projection already landed)."""
    if not docs:
        return 0

    body: list[dict] = []
    targets: dict[str, content_indexes.WriteTarget] = {}
    for doc in docs:
        tenant = doc["tenant_id"]
        if tenant not in targets:
            targets[tenant] = content_indexes.resolve_write_target(FAMILY, tenant, KIND)
        target = targets[tenant]
        identity = doc_id(
            doc["tenant_id"],
            doc["asset_id"],
            doc["namespace"],
            doc["chunk_start_ms"],
            doc["segment_id"],
            doc.get("mount_path"),
            doc.get("relationship_id"),
        )
        # The id also goes INTO the body. The index maps `doc_id`, and a mapped field
        # nothing writes is worse than an absent one — a `term` on it matches nothing while
        # looking like a working filter. It is load-bearing: the read path's materialized
        # result set stores row identities and fetches documents by id, so a row with no
        # `doc_id` is a row no page can render.
        document = {**doc, "doc_id": identity, content_indexes.KIND_FIELD: KIND.value}
        content_indexes.assert_document_matches(target, document)
        body.append(
            {
                "index": {
                    "_index": target.index,
                    "_id": identity,
                    "version": int(doc["chunk_rev"]),
                    "version_type": "external_gte",
                }
            }
        )
        body.append(document)

    response = _get_client().bulk(body=body, refresh=False)
    if response.get("errors"):
        failures = [
            item["index"]
            for item in response.get("items", [])
            if item.get("index", {}).get("error")
            and item["index"]["error"].get("type") != "version_conflict_engine_exception"
        ]
        if failures:
            # Surface the FIRST real failure: a mapping conflict repeats identically across
            # every row, and the message is what makes it diagnosable. Raising hands the
            # batch back to the partial-failure machinery for retry.
            raise RuntimeError(f"Segment bulk index failed: {failures[0].get('error')}")

    return len(docs)


def delete_chunk_documents(
    tenant_id: str,
    asset_id: str,
    namespace: str,
    chunk_start_ms: int,
    *,
    keep_ids: set[str] | None = None,
    below_rev: int | None = None,
) -> int:
    """Delete one chunk's documents other than ``keep_ids`` (the units just written) or,
    with ``below_rev``, those projected from an older ``rev``. Chunk-local: nothing of
    another chunk is touched, so the cost is the chunk's size, never the lane's."""
    must = _lane_query(asset_id, namespace)
    must.append({"term": {"chunk_start_ms": int(chunk_start_ms)}})
    query: dict = {"bool": {"must": must}}
    if keep_ids:
        query["bool"]["must_not"] = [{"ids": {"values": sorted(keep_ids)}}]
    if below_rev is not None:
        must.append({"range": {"chunk_rev": {"lt": int(below_rev)}}})
    response = content_indexes.delete_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": query},
        conflicts="proceed",  # a concurrent re-projection is not an error
        refresh=True,
        ignore=[404],
    )
    return int((response or {}).get("deleted", 0))


def delete_lane_documents(tenant_id: str, asset_id: str, namespace: str) -> int:
    """Withdraw a whole lane: a namespace that stopped being indexed, or a purged lane."""
    response = content_indexes.delete_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": {"bool": {"must": _lane_query(asset_id, namespace)}}},
        conflicts="proceed",
        refresh=True,
        ignore=[404],
    )
    deleted = int((response or {}).get("deleted", 0))
    if deleted:
        logger.info(
            "Withdrew a lane's segment documents",
            extra={"asset_id": asset_id, "namespace": namespace, "deleted": deleted},
        )
    return deleted


def update_asset_fields(tenant_id: str, asset_id: str, fields: dict) -> int:
    """Propagate asset-level fields (facets, access envelope) to every segment document
    of the asset in one ``update_by_query``, so no lane is re-read."""
    if not fields:
        return 0
    script = "; ".join(f"ctx._source.{name} = params.{name}" for name in fields)
    response = content_indexes.update_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={
            "query": {"term": {"asset_id": asset_id}},
            "script": {"source": script, "lang": "painless", "params": fields},
        },
        conflicts="proceed",
        ignore=[404],
    )
    return int((response or {}).get("updated", 0))


def delete_asset_segments(tenant_id: str, asset_id: str) -> int:
    """Delete every SEGMENT document for an asset, leaving the asset itself.

    The `document_kind` filter is load-bearing, not defensive. In the unified index
    the asset document shares this `tenant_id` and `asset_id`, so without it this
    function would delete the asset while claiming to delete its segments — and the
    caller here is a segment-lane trigger that has no mandate over the asset.
    Removing the asset too is `index_assets.delete_asset`'s job, on an actual
    asset-deletion event.
    """
    response = content_indexes.delete_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": {"term": {"asset_id": asset_id}}},
        conflicts="proceed",
        ignore=[404],
    )
    return int((response or {}).get("deleted", 0))


def update_asset_segments(tenant_id: str, asset_id: str, fields: dict) -> int:
    """Set ``fields`` on every SEGMENT document of an asset, in place.

    For facts that belong to the ASSET but ride every segment document — the entity links
    (0). Re-projecting every lane to change them would re-read thousands of
    rows for four fields; a painless `update_by_query` scoped like
    :func:`delete_asset_segments` (same `document_kind` guard, for the same reason) is the
    right cost. ``conflicts=proceed``: a document the indexer rewrote meanwhile already
    carries the fresh value. Returns the number of documents updated.
    """
    if not fields:
        return 0
    response = content_indexes.update_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={
            "query": {"term": {"asset_id": asset_id}},
            "script": {
                "lang": "painless",
                "source": "; ".join(f"ctx._source.{k} = params.{k}" for k in sorted(fields)),
                "params": fields,
            },
        },
        conflicts="proceed",
        ignore=[404],
    )
    return int((response or {}).get("updated", 0))


#: Page size for reading an asset's segment documents back.
_SEGMENT_READ_PAGE = 500


def asset_segment_views(tenant_id: str, asset_id: str) -> list[dict]:
    """Every SEGMENT document of an asset, reduced to what evidence matching reads.

    ``[{"id", "namespace", "start_ms", "end_ms", "payload"}]``, where ``payload`` is the
    lane payload the indexer wrote under ``metadata.{namespace}``. Paged with
    ``search_after`` on ``doc_id`` so a long programme's thousands of rows are all read.
    """
    views: list[dict] = []
    search_after: list | None = None
    while True:
        body: dict = {
            "size": _SEGMENT_READ_PAGE,
            "_source": ["namespace", "start_ms", "end_ms", "metadata"],
            "query": {"term": {"asset_id": asset_id}},
            "sort": [{"doc_id": "asc"}],
        }
        if search_after is not None:
            body["search_after"] = search_after
        response = content_indexes.search(
            _get_client(), FAMILY, KIND, tenant=tenant_id, body=body, lifecycle=False, ignore=[404]
        )
        hits = ((response or {}).get("hits") or {}).get("hits") or []
        for hit in hits:
            source = hit.get("_source") or {}
            namespace = str(source.get("namespace") or "")
            metadata = source.get("metadata") or {}
            views.append(
                {
                    "id": hit.get("_id"),
                    "namespace": namespace,
                    "start_ms": source.get("start_ms"),
                    "end_ms": source.get("end_ms"),
                    "payload": metadata.get(namespace) if isinstance(metadata, dict) else {},
                }
            )
        if len(hits) < _SEGMENT_READ_PAGE:
            return views
        search_after = hits[-1].get("sort")
        if not search_after:
            return views


def update_segment_fields(tenant_id: str, updates: list[tuple[str, dict]]) -> int:
    """Partial-update fields on segment documents by id, in one bulk call per 500.

    For per-segment facts (entity evidence) that ``update_asset_segments`` cannot set
    because each document gets a different value. A document deleted meanwhile is
    skipped (404), not an error. Returns the number updated.
    """
    index = content_indexes.resolve_write_target(FAMILY, tenant_id, KIND).index
    updated = 0
    for start in range(0, len(updates), _SEGMENT_READ_PAGE):
        chunk = updates[start : start + _SEGMENT_READ_PAGE]
        body: list[dict] = []
        for identity, fields in chunk:
            if not identity.startswith(f"{tenant_id}:"):
                # A segment id leads with its tenant, so an id from another tenant is a
                # caller bug, refused rather than written through this tenant's alias.
                raise ValueError(f"Segment id {identity!r} is not tenant {tenant_id!r}'s.")
            body.append({"update": {"_index": index, "_id": identity}})
            body.append({"doc": fields})
        if not body:
            continue
        response = _get_client().bulk(body=body, refresh=False)
        for item in response.get("items", []):
            result = item.get("update", {})
            error = result.get("error")
            if error and result.get("status") != 404:
                raise RuntimeError(f"Segment evidence update failed: {error}")
            if not error:
                updated += 1
    return updated
