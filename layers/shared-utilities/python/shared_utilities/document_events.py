"""``DocumentIndexed`` and ``DocumentDeleted``: the search-document writers' change signal.

Every writer of an asset or an entity search document emits one of these after the write
or the delete succeeds, so Search can read the document and evaluate its saved matches.
The contracts are ``contracts/events/document-indexed.schema.json`` and
``document-deleted.schema.json``; the audit of every writer is
``openwiki/records/specs/collections-redesign/audit-document-writers.md``.

``docSeq`` is the document's sequence: the external version of its index write. A delete
carries the next sequence after the last one allocated, so a consumer that sees both
orders them by it.

Publishing goes through :func:`shared_utilities.events.publish_events`, which splits a
batch to the PutEvents entry and size limits and checks each entry. Publishing never
raises, so a failed publish is logged here and is healed by the document's next write.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import ClassVar

from shared_utilities.content_indexes import DocumentKind
from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.events import publish_events

logger = logging.getLogger(__name__)

__all__ = [
    "DOCUMENT_KINDS",
    "DocumentDeleted",
    "DocumentIndexed",
    "document_deleted",
    "document_indexed",
    "publish_document_events",
]

#: The document kinds that carry these events, and the source each is emitted under.
DOCUMENT_KINDS = {
    DocumentKind.ASSET.value: EventSources.ASSETS,
    DocumentKind.ENTITY.value: EventSources.ENTITIES,
}


@dataclass
class DocumentIndexed:
    """A search document was written (created or replaced)."""

    tenant_id: str
    kind: str
    id: str
    docSeq: int  # noqa: N815 - the contract's field name
    source: str = ""
    detail_type: str = field(default=EventTypes.DOCUMENT_INDEXED, init=False)
    #: One group per document: its writes and its delete stay in order.
    event_group_by: ClassVar[str | None] = "id"


@dataclass
class DocumentDeleted:
    """A search document was deleted."""

    tenant_id: str
    kind: str
    id: str
    docSeq: int  # noqa: N815 - the contract's field name
    source: str = ""
    detail_type: str = field(default=EventTypes.DOCUMENT_DELETED, init=False)
    event_group_by: ClassVar[str | None] = "id"


def _source_of(kind: str) -> str:
    try:
        return DOCUMENT_KINDS[str(kind)]
    except KeyError:
        raise ValueError(f"{kind!r} documents do not carry document events") from None


def document_indexed(
    tenant_id: str, kind: DocumentKind | str, doc_id: str, doc_seq: int
) -> DocumentIndexed:
    """The event for one written document, under its family's source."""
    kind = str(DocumentKind(kind).value)
    return DocumentIndexed(tenant_id, kind, doc_id, int(doc_seq), source=_source_of(kind))


def document_deleted(
    tenant_id: str, kind: DocumentKind | str, doc_id: str, doc_seq: int
) -> DocumentDeleted:
    """The event for one deleted document, under its family's source."""
    kind = str(DocumentKind(kind).value)
    return DocumentDeleted(tenant_id, kind, doc_id, int(doc_seq), source=_source_of(kind))


def publish_document_events(events: Iterable[DocumentIndexed | DocumentDeleted]) -> int:
    """Publish document events in as few PutEvents calls as the bus allows.

    Returns how many were accepted. A rejected or unpublished event is logged at ERROR and
    not raised: the write it reports has already happened.
    """
    batch = list(events)
    if not batch:
        return 0
    results = publish_events(batch)
    failed = [event for event, event_id in zip(batch, results, strict=True) if event_id is None]
    if failed:
        logger.error(
            "Document events were not published",
            extra={
                "failed": len(failed),
                "total": len(batch),
                "first": {"kind": failed[0].kind, "id": failed[0].id},
            },
        )
    return len(batch) - len(failed)
