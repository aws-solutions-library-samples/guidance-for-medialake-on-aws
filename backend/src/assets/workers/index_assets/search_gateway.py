"""The asset indexer's writes: the tenant's ``assets`` index, kind ``asset``.

There is no index name here. ``content_indexes.resolve_write_target`` builds the tenant's
write alias (``assets_{t}_write``) from the family and the kind, so a stack that forgets a
variable cannot write into an index no reader queries, and one tenant's document cannot
land in another tenant's index. ``assert_document_matches`` refuses a document whose
``tenant_id`` or ``document_kind`` is not the target's, which is what scopes a by-id write.

A write to a tenant whose index does not exist yet fails with ``index_not_found``; the
handler parks the message (``shared_utilities.parked_writes``). Nothing is swallowed here.

No call forces a refresh: the content-index write role holds no refresh permission, and a
refresh per purge cost a cluster-wide refresh for nothing a reader waits on.
"""

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger()

FAMILY = Family.ASSETS
KIND = DocumentKind.ASSET


def _get_client():
    from opensearch_client import get_client

    return get_client()


def _doc_id(tenant_id: str, asset_id: str) -> str:
    """Build the OpenSearch document ID: ``{tenant_id}:{asset_id}``."""
    return f"{tenant_id}:{asset_id}"


def index_asset(doc: dict, *, doc_seq: int | None = None) -> bool:
    """Index a full asset document into OpenSearch. Returns False if it was stale.

    Uses ``{tenant_id}:{asset_id}`` as the document ID for idempotent indexing.

    The id is also written INTO the body as ``doc_id``. The projection maps that field, and
    a mapped field nothing writes is worse than an absent one: a ``term`` on it matches
    nothing while looking like a working filter. It is load-bearing now — the read path's
    materialized result set stores row identities and fetches documents by id, so a row with
    no ``doc_id`` is a row no page can render.

    ``doc_seq`` (allocated by the caller before it read the source) is written as the
    document's external version: OpenSearch refuses an older one with a version
    conflict, which here means a newer rebuild already landed and this one is dropped.
    """
    doc_id = _doc_id(doc["tenant_id"], doc["asset_id"])
    target = content_indexes.resolve_write_target(FAMILY, doc["tenant_id"], KIND)
    body = {**doc, "doc_id": doc_id, content_indexes.KIND_FIELD: KIND.value}
    content_indexes.assert_document_matches(target, body)
    logger.debug("Indexing asset document", extra={"doc_id": doc_id, "doc_seq": doc_seq})
    kwargs: dict = {"index": target.index, "id": doc_id, "body": body}
    if doc_seq is not None:
        kwargs["body"]["doc_seq"] = int(doc_seq)
        kwargs["version"] = int(doc_seq)
        kwargs["version_type"] = "external"
    try:
        _get_client().index(**kwargs)
    except Exception as exc:  # noqa: BLE001 — only a version conflict is swallowed
        if _is_version_conflict(exc):
            logger.info(
                "Skipped a stale asset rebuild (a newer one already landed)",
                extra={"doc_id": doc_id, "doc_seq": doc_seq},
            )
            return False
        raise
    return True


def _is_version_conflict(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status == 409:
        return True
    return "version_conflict_engine_exception" in str(exc)


def delete_asset(tenant_id: str, asset_id: str) -> int:
    """Delete an asset's document from the tenant's ``assets`` index (kind ``asset``).

    Segments are NOT removed here, and that is a real change from when the two kinds
    shared one index. This method used to delete by query with no ``document_kind``
    filter precisely so it swept the asset's segments too; with one index per kind that
    sweep can no longer reach them, and leaving the old comment in place would have
    described a cascade that had silently stopped happening.

    The cascade is not lost — it is owned by the segment indexer, independently and by a
    different trigger. A purge removes the asset's ``META#CORE`` row, the assets-table
    stream delivers that REMOVE to ``index_segments``, and ``classify_stream_record``
    turns it into ``delete_asset_segments``. So both projections are reconciled from the
    same underlying fact, each by the writer that owns its index. Deleting another
    projection from here would mean this worker writing an index it does not own, and
    needing an FGAC grant for it.

    Still by QUERY rather than by id: an id delete assumes the document id scheme, and a
    by-query delete on ``asset_id`` is correct whatever the id is. ``content_indexes``
    adds the ``tenant_id`` and ``document_kind`` terms, so the delete cannot reach the
    asset's segment documents, which live under the ``segments`` aliases.

    Returns the number of documents removed. ``conflicts="proceed"`` because a
    concurrent re-index is not an error, and the deletion still wins: the reindex
    writes documents this pass may miss, which the next delete reconciles.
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
    deleted = int((response or {}).get("deleted", 0))
    logger.info(
        "Deleted asset documents from the asset projection; segments are removed "
        "independently by the segment indexer on the same purge",
        extra={"tenant_id": tenant_id, "asset_id": asset_id, "deleted": deleted},
    )
    return deleted
