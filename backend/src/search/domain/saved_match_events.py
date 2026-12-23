"""Search's saved-match events: the one place they are defined and built.

``SavedMatchHit`` and ``SavedMatchMiss`` answer "did this document change a match".
``SavedMatchBackfillCompleted`` ends a backfill. The match worker and the backfill worker both
build their hits here (:func:`hit`), so a hit is the same event whichever of them emitted it;
a backfill's hits carry a ``backfillId``.

Dataclasses rather than dicts because ``publish_events`` derives the EventBridge ``Source`` and
``DetailType`` from ``source`` and ``detail_type`` and serialises the rest. The contracts are
``contracts/events/saved-match-hit.schema.json``, ``saved-match-miss.schema.json`` and
``saved-match-backfill-completed.schema.json``; field names follow them (``savedMatchVersion``,
``docSeq``, ``backfillId`` and ``hitCount`` are camelCase, the rest snake_case).

Search does not know what a saved match is for. ``owner_ref`` is the registrant's own handle
(``collection:{collectionId}:rule:{ruleId}``) and is passed through untouched.

``savedMatchVersion`` is the version of the saved match the evaluation ran against; the
consumer ignores a result older than the version it holds. ``docSeq`` is the document's
sequence, the consumer's last-writer-wins key.

**Grouping.** Every event is in one EventsV2 group per ``owner_ref``. A consumer therefore sees
the hits, misses and completion of one saved match in the order they were emitted: a miss
after the hit it undoes, and a completion after the hits of its backfill. Different saved
matches proceed in parallel.

Pure: no AWS imports.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import ClassVar

from shared_utilities import EventTypes

SOURCE = "media-lake.search"

__all__ = [
    "SOURCE",
    "SavedMatchBackfillCompleted",
    "SavedMatchFailed",
    "SavedMatchHit",
    "SavedMatchMiss",
    "completed",
    "failed",
    "hit",
    "miss",
    "hits_for_page",
]


@dataclass
class SavedMatchHit:
    """A document newly satisfies a saved match."""

    tenant_id: str
    saved_match_id: str
    owner_ref: str
    savedMatchVersion: int  # noqa: N815 - the contract's field name
    document_kind: str
    document_id: str
    docSeq: int  # noqa: N815 - the contract's field name
    #: Set when the hit comes from a backfill job; left out of the event otherwise.
    backfillId: str | None = None  # noqa: N815 - the contract's field name
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SAVED_MATCH_HIT, init=False)
    #: Per-document machine-to-machine fact for the registrant, not user activity.
    activity: ClassVar[None] = None
    #: One group per saved match: its events reach a consumer in the order they were emitted.
    event_group_by: ClassVar[str | None] = "owner_ref"
    event_omit_when_none: ClassVar[tuple[str, ...]] = ("backfillId",)


@dataclass
class SavedMatchMiss:
    """A document that satisfied a saved match no longer does."""

    tenant_id: str
    saved_match_id: str
    owner_ref: str
    savedMatchVersion: int  # noqa: N815 - the contract's field name
    document_kind: str
    document_id: str
    docSeq: int  # noqa: N815 - the contract's field name
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SAVED_MATCH_MISS, init=False)
    #: Per-document machine-to-machine fact for the registrant, not user activity.
    activity: ClassVar[None] = None
    #: One group per saved match: its events reach a consumer in the order they were emitted.
    event_group_by: ClassVar[str | None] = "owner_ref"


@dataclass
class SavedMatchBackfillCompleted:
    """A backfill read every document."""

    tenant_id: str
    saved_match_id: str
    owner_ref: str
    backfillId: str  # noqa: N815 - the contract's field name
    savedMatchVersion: int  # noqa: N815 - the contract's field name
    hitCount: int  # noqa: N815 - the contract's field name
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SAVED_MATCH_BACKFILL_COMPLETED, init=False)
    #: Machine-to-machine end-of-backfill marker for the registrant, not user activity.
    activity: ClassVar[None] = None
    #: Same group as the hits of this saved match, so the completion follows them.
    event_group_by: ClassVar[str | None] = "owner_ref"


@dataclass
class SavedMatchFailed:
    """A saved match's stored rule no longer validates (a field it tests was removed).

    Emitted once, at the transition. The saved match has no percolator document afterwards and
    emits no hits until a new version replaces it.
    """

    tenant_id: str
    saved_match_id: str
    owner_ref: str
    savedMatchVersion: int  # noqa: N815 - the contract's field name
    #: ``FIELD_REMOVED`` or ``RULE_INVALID``.
    reason: str
    #: The removed field ids (empty for ``RULE_INVALID``).
    failedFields: list[str]  # noqa: N815 - the contract's field name
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SAVED_MATCH_FAILED, init=False)
    #: Machine-to-machine fact for the registrant, which owns the user-facing
    #: resource (search only holds its opaque ``owner_ref``) and surfaces the failure.
    activity: ClassVar[None] = None
    #: Same group as the saved match's other events.
    event_group_by: ClassVar[str | None] = "owner_ref"


def failed(
    *,
    tenant_id: str,
    saved_match_id: str,
    owner_ref: str,
    version: int,
    reason: str,
    failed_fields: Iterable[str],
) -> SavedMatchFailed:
    """The failure of one saved match."""
    return SavedMatchFailed(
        tenant_id=tenant_id,
        saved_match_id=saved_match_id,
        owner_ref=owner_ref,
        savedMatchVersion=version,
        reason=reason,
        failedFields=list(failed_fields),
    )


def hit(
    *,
    tenant_id: str,
    saved_match_id: str,
    owner_ref: str,
    version: int,
    document_kind: str,
    document_id: str,
    doc_seq: int,
    backfill_id: str | None = None,
) -> SavedMatchHit:
    """The hit for one document and saved match. ``backfill_id`` only from a backfill."""
    return SavedMatchHit(
        tenant_id=tenant_id,
        saved_match_id=saved_match_id,
        owner_ref=owner_ref,
        savedMatchVersion=version,
        document_kind=document_kind,
        document_id=document_id,
        docSeq=doc_seq,
        backfillId=backfill_id,
    )


def miss(
    *,
    tenant_id: str,
    saved_match_id: str,
    owner_ref: str,
    version: int,
    document_kind: str,
    document_id: str,
    doc_seq: int,
) -> SavedMatchMiss:
    """The miss for one document and saved match."""
    return SavedMatchMiss(
        tenant_id=tenant_id,
        saved_match_id=saved_match_id,
        owner_ref=owner_ref,
        savedMatchVersion=version,
        document_kind=document_kind,
        document_id=document_id,
        docSeq=doc_seq,
    )


def completed(
    *,
    tenant_id: str,
    saved_match_id: str,
    owner_ref: str,
    backfill_id: str,
    version: int,
    hit_count: int,
) -> SavedMatchBackfillCompleted:
    """The end of a backfill, carrying the number of hits it emitted."""
    return SavedMatchBackfillCompleted(
        tenant_id=tenant_id,
        saved_match_id=saved_match_id,
        owner_ref=owner_ref,
        backfillId=backfill_id,
        savedMatchVersion=version,
        hitCount=hit_count,
    )


def hits_for_page(
    *,
    tenant_id: str,
    saved_match_id: str,
    owner_ref: str,
    version: int,
    document_kind: str,
    backfill_id: str,
    documents: Iterable[tuple[str, int]],
) -> list[SavedMatchHit]:
    """One backfill hit per ``(document_id, doc_seq)`` of a scanned page."""
    return [
        hit(
            tenant_id=tenant_id,
            saved_match_id=saved_match_id,
            owner_ref=owner_ref,
            version=version,
            document_kind=document_kind,
            document_id=document_id,
            doc_seq=doc_seq,
            backfill_id=backfill_id,
        )
        for document_id, doc_seq in documents
    ]
