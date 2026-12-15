"""Evaluate one document's saved matches and say what changed.

    DocumentIndexed / DocumentDeleted
        │
        ├─ tenant holds no saved matches ........ nothing to evaluate
        ├─ stored evaluation is newer ........... ignored
        │
        read the document ► percolate it against the tenant's saved matches
        │
        compare with the document's match state
        │
        ├─ newly matched ...... SavedMatchHit
        ├─ no longer matched .. SavedMatchMiss
        └─ unchanged .......... nothing

The state (``infra/saved_match_state``) is the only memory, so a metadata edit that changes
nothing a rule tests produces no event, and a redelivered event produces none either: the
second evaluation finds the state the first one wrote.

**Order of effects.** Events are published first and the state is written second. A failure
between the two repeats the events on retry (consumers apply last-writer-wins on ``docSeq``
and ignore a repeat); the other order would lose them.

**``docSeq``.** An event older than the stored evaluation is ignored. An event of the same
``docSeq`` is evaluated again, because the mapping backfill announces a document under the
sequence it already has when only the mapping changed. The evaluation is recorded under the
higher of the event's sequence and the sequence the document itself carries, because the
document read may already be a later write than the event that triggered the read.

**Only saved matches of the document's kind** are evaluated: an asset is never tested against
an entity rule.

**A saved match that was removed** since the document last matched it gets no ``SavedMatchMiss``:
its owner deregistered it and has already dealt with what it held. The state forgets it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from aws_lambda_powertools import Logger
from domain import saved_match_events
from domain.saved_match_events import SavedMatchHit, SavedMatchMiss
from infra import saved_match_index, saved_match_state, saved_match_store
from infra.content_kinds import index_doc_id
from infra.saved_match_state import DocumentMatchState, MatchedSavedMatch

from shared_utilities import EventTypes
from shared_utilities.content_indexes import (
    ContentIndexError,
    DocumentKind,
    assert_tenant,
    family_of,
    fetch_by_ids,
)
from shared_utilities.events import publish_events

logger = Logger(child=True)

__all__ = [
    "DocumentEvent",
    "DocumentNotVisible",
    "EventNotPublished",
    "MalformedEvent",
    "Outcome",
    "Result",
    "parse_event",
    "process",
]

#: The kinds that carry saved matches. Segments and the rest never announce themselves.
EVALUATED_KINDS = frozenset({DocumentKind.ASSET.value, DocumentKind.ENTITY.value})

#: A written document becomes searchable on the next refresh (one second by default). The
#: event travels the bus and a queue first, so this is rarely needed; when it is, the read
#: waits this long between attempts before giving the queue the retry.
READ_ATTEMPTS = 3
READ_WAIT_SECONDS = 1.5


class MalformedEvent(ValueError):
    """The message is not a document event this worker can read. Retrying cannot fix it."""


class DocumentNotVisible(RuntimeError):
    """The index still serves an older write than the event announced. Retry later."""


class EventNotPublished(RuntimeError):
    """A hit or miss was not accepted by the bus. Retry: the state was not written."""


class Outcome(StrEnum):
    EVALUATED = "evaluated"
    DELETED = "deleted"
    #: The tenant holds no saved matches, so nothing was read or percolated.
    NO_SAVED_MATCHES = "no-saved-matches"
    #: The document's stored evaluation is newer than the event.
    STALE_EVENT = "stale-event"
    #: The index no longer holds the document: handled as a delete.
    DOCUMENT_MISSING = "document-missing"
    #: Not an asset or an entity.
    IGNORED_KIND = "ignored-kind"


@dataclass(frozen=True)
class DocumentEvent:
    """A ``DocumentIndexed`` or ``DocumentDeleted`` event, read."""

    tenant_id: str
    kind: str
    id: str
    doc_seq: int
    deleted: bool
    #: Epoch seconds of the event's own ``timestamp``, or ``None`` when it has none.
    emitted_at: float | None = None


@dataclass(frozen=True)
class Result:
    """What one event did."""

    outcome: Outcome
    hits: int = 0
    misses: int = 0
    #: Whether a percolation ran (the cost the evaluation metric counts).
    evaluated: bool = False
    lag_seconds: float | None = None


def _timestamp(raw: Any) -> float | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def parse_event(detail_type: str, detail: Any) -> DocumentEvent:
    """Read a document event.

    Raises:
        MalformedEvent: the detail-type is not a document event, or a required field is
            missing or of the wrong type, or the tenant is not a tenant id.
    """
    if detail_type not in (EventTypes.DOCUMENT_INDEXED, EventTypes.DOCUMENT_DELETED):
        raise MalformedEvent(f"{detail_type!r} is not a document event")
    if not isinstance(detail, dict):
        raise MalformedEvent("detail must be an object")
    tenant_id, kind, doc_id, doc_seq = (
        detail.get("tenant_id"),
        detail.get("kind"),
        detail.get("id"),
        detail.get("docSeq"),
    )
    if not all(isinstance(v, str) and v for v in (tenant_id, kind, doc_id)):
        raise MalformedEvent("tenant_id, kind and id must be non-empty strings")
    if isinstance(doc_seq, bool) or not isinstance(doc_seq, int) or doc_seq < 0:
        raise MalformedEvent("docSeq must be a non-negative integer")
    try:
        assert_tenant(tenant_id)
    except (ValueError, ContentIndexError) as exc:
        raise MalformedEvent(str(exc)) from exc
    return DocumentEvent(
        tenant_id=tenant_id,
        kind=kind,
        id=doc_id,
        doc_seq=doc_seq,
        deleted=detail_type == EventTypes.DOCUMENT_DELETED,
        emitted_at=_timestamp(detail.get("timestamp")),
    )


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _read_document(
    client: Any, event: DocumentEvent, sleep: Callable[[float], None]
) -> dict[str, Any] | None:
    """The document as the owning index holds it, once it is at least as new as the event.

    ``None`` when the index has no such document. Raises ``DocumentNotVisible`` when it holds
    an older write than the event announced and does not catch up within the attempts.
    """
    family, kind = family_of(event.kind), DocumentKind(event.kind)
    # The index holds the document under ``{tenant}:{id}``; the event names the bare id.
    doc_id = index_doc_id(event.tenant_id, event.id)
    seen_seq: int | None = None
    for attempt in range(READ_ATTEMPTS):
        found = fetch_by_ids(
            client, family, kind, tenant=event.tenant_id, ids=[doc_id], lifecycle=False
        )
        source = found.get(doc_id)
        if source is None:
            seen_seq = None
        else:
            raw_seq = source.get("doc_seq")
            # A document with no sequence of its own cannot be older than its event.
            seen_seq = int(raw_seq) if isinstance(raw_seq, int) else event.doc_seq
            if seen_seq >= event.doc_seq:
                return source
        if attempt + 1 < READ_ATTEMPTS:
            sleep(READ_WAIT_SECONDS)
    if seen_seq is not None:
        raise DocumentNotVisible(
            f"{event.kind} {event.id} is at docSeq {seen_seq} in the index; "
            f"the event announced {event.doc_seq}"
        )
    return None


def _publish(events: list[SavedMatchHit | SavedMatchMiss]) -> None:
    if not events:
        return
    ids = publish_events(events)
    failed = sum(1 for event_id in ids if event_id is None)
    if failed:
        raise EventNotPublished(f"{failed} of {len(events)} saved-match events were not accepted")


def _current_version(tenant_id: str, owner_ref: str) -> int | None:
    """The version a saved match is registered at now, or ``None`` when it is gone."""
    record = saved_match_store.get(tenant_id, owner_ref)
    return record.saved_match_version if record is not None else None


def _misses(
    event: DocumentEvent,
    lost: dict[str, MatchedSavedMatch],
    doc_seq: int,
) -> list[SavedMatchMiss]:
    """A miss for each lost match that is still registered, at its current version."""
    misses = []
    for saved_match_id, entry in sorted(lost.items()):
        version = _current_version(event.tenant_id, entry.owner_ref)
        if version is None:
            continue
        misses.append(
            saved_match_events.miss(
                tenant_id=event.tenant_id,
                saved_match_id=saved_match_id,
                owner_ref=entry.owner_ref,
                version=version,
                document_kind=event.kind,
                document_id=event.id,
                doc_seq=doc_seq,
            )
        )
    return misses


def _lag(event: DocumentEvent) -> float | None:
    if event.emitted_at is None:
        return None
    return max(0.0, time.time() - event.emitted_at)


def _clear(event: DocumentEvent, previous: DocumentMatchState | None, outcome: Outcome) -> Result:
    """The document is gone: a miss for every match it held, then forget it."""
    misses = _misses(event, previous.matched if previous else {}, event.doc_seq)
    _publish(misses)
    if previous is not None:
        saved_match_state.delete(event.tenant_id, event.kind, event.id, up_to_seq=event.doc_seq)
    return Result(outcome, misses=len(misses), lag_seconds=_lag(event))


def process(
    event: DocumentEvent,
    *,
    client: Any,
    sleep: Callable[[float], None] = time.sleep,
) -> Result:
    """Apply one document event. Idempotent: a repeat finds the state its predecessor wrote.

    Raises:
        DocumentNotVisible: the index has not caught up with the event; retry.
        EventNotPublished: the bus refused an event; retry. The state is untouched.
    """
    if event.kind not in EVALUATED_KINDS:
        return Result(Outcome.IGNORED_KIND)

    previous = saved_match_state.get(event.tenant_id, event.kind, event.id)
    if previous is not None and previous.doc_seq > event.doc_seq:
        return Result(Outcome.STALE_EVENT, lag_seconds=_lag(event))

    if event.deleted:
        return _clear(event, previous, Outcome.DELETED)

    if saved_match_store.count(event.tenant_id) == 0:
        return Result(Outcome.NO_SAVED_MATCHES, lag_seconds=_lag(event))

    source = _read_document(client, event, sleep)
    if source is None:
        logger.warning(
            "Document is not in the index; treating it as deleted",
            extra={"tenant_id": event.tenant_id, "kind": event.kind, "document_id": event.id},
        )
        return _clear(event, previous, Outcome.DOCUMENT_MISSING)

    raw_seq = source.get("doc_seq")
    doc_seq = max(event.doc_seq, raw_seq if isinstance(raw_seq, int) else 0)
    document = {**source, "document_kind": event.kind, "tenant_id": event.tenant_id}
    try:
        answers = saved_match_index.percolate(client, event.tenant_id, event.kind, document)
    except saved_match_index.PercolatorIndexMissing:
        # A tenant whose first saved match is not registered yet has no index: nothing can
        # match, and no state is recorded, so the backfill that follows registration evaluates it.
        logger.info(
            "Tenant has no percolator index yet; nothing to evaluate",
            extra={"tenant_id": event.tenant_id, "kind": event.kind, "document_id": event.id},
        )
        return Result(Outcome.NO_SAVED_MATCHES, lag_seconds=_lag(event))
    current = {
        a["saved_match_id"]: MatchedSavedMatch(a["owner_ref"], a["saved_match_version"])
        for a in answers
    }
    before = previous.matched if previous else {}
    gained = {i: m for i, m in current.items() if i not in before}
    lost = {i: m for i, m in before.items() if i not in current}

    hits = [
        saved_match_events.hit(
            tenant_id=event.tenant_id,
            saved_match_id=saved_match_id,
            owner_ref=entry.owner_ref,
            version=entry.version,
            document_kind=event.kind,
            document_id=event.id,
            doc_seq=doc_seq,
        )
        for saved_match_id, entry in sorted(gained.items())
    ]
    misses = _misses(event, lost, doc_seq)
    _publish([*hits, *misses])

    # An unchanged answer at an unchanged sequence leaves the stored state as it is.
    if previous is None or previous.doc_seq != doc_seq or current != before:
        written = saved_match_state.put(
            event.tenant_id,
            event.kind,
            event.id,
            DocumentMatchState(doc_seq=doc_seq, matched=current),
            _now_iso(),
        )
        if not written:
            logger.info(
                "A newer evaluation already holds the document's state",
                extra={"tenant_id": event.tenant_id, "document_id": event.id, "doc_seq": doc_seq},
            )
    return Result(
        Outcome.EVALUATED,
        hits=len(hits),
        misses=len(misses),
        evaluated=True,
        lag_seconds=_lag(event),
    )
