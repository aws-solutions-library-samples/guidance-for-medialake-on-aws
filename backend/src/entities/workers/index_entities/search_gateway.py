"""The entity indexer's writes: the tenant's ``entities`` index, kind ``entity``.

There is no index name here. ``content_indexes.resolve_write_target`` builds the tenant's
write alias (``entities_{t}_write``) from the family and the kind, and
``assert_document_matches`` refuses a document whose ``tenant_id`` or ``document_kind`` is
not the target's. Relationship documents share the physical index and are written by the
read plane under kind ``relationship``; this writer never touches them.

A write to a tenant whose index does not exist yet fails with ``index_not_found``; the
handler parks the message. Nothing is swallowed here.
"""

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import DocumentKind, Family

logger = Logger()

FAMILY = Family.ENTITIES
KIND = DocumentKind.ENTITY

#: Kept for callers that stamp the kind themselves.
DOCUMENT_KIND_ENTITY = KIND.value


def _get_client():
    from opensearch_client import get_client

    return get_client()


def _doc_id(tenant_id: str, entity_id: str) -> str:
    """Build the OpenSearch document id: ``{tenant_id}:{entity_id}``."""
    return f"{tenant_id}:{entity_id}"


def index_entity(doc: dict) -> None:
    """Index (create or replace) an entity document.

    The id is also written INTO the body as ``doc_id``, and the kind as
    ``document_kind``: the read path's materialized result set stores row identities and
    fetches page documents by id, and routes each row back by its kind, so a row missing
    either is silently dropped from the page.
    """
    doc_id = _doc_id(doc["tenant_id"], doc["entity_id"])
    target = content_indexes.resolve_write_target(FAMILY, doc["tenant_id"], KIND)
    body = {**doc, "doc_id": doc_id, content_indexes.KIND_FIELD: KIND.value}
    content_indexes.assert_document_matches(target, body)
    logger.debug("Indexing entity document", extra={"doc_id": doc_id})
    _get_client().index(index=target.index, id=doc_id, body=body)


def delete_entity(tenant_id: str, entity_id: str) -> None:
    """Delete an entity document (idempotent; a missing document is not an error).

    By query on ``entity_id`` through ``content_indexes``, so the tenant and kind filters
    keep it from reaching a relationship document that shares the index.
    """
    content_indexes.delete_by_query(
        _get_client(),
        FAMILY,
        KIND,
        tenant=tenant_id,
        body={"query": {"term": {"entity_id": entity_id}}},
        conflicts="proceed",
        ignore=[404],
    )
    logger.debug("Deleted entity document", extra={"doc_id": _doc_id(tenant_id, entity_id)})
