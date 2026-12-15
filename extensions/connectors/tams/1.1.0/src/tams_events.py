"""The TAMS events this connector publishes, and the one way it publishes them.

Every TAMS store event type maps to one Media Lake event (``source:
media-lake.connectors``, live-source), and three things the
connector itself observes get names in the same family:

==========================  ==========================  ==============================
TAMS store event            Media Lake event            beside the envelope
==========================  ==========================  ==============================
``flows/segments_added``    ``TamsFlowSegmentsAdded``   ``flow_id``, ``head``, ...
``flows/segments_deleted``  ``TamsFlowSegmentsDeleted`` ``flow_id``, ``available_from``
``flows/created|updated|``  ``TamsFlowCreated`` ...     ``flow_id``, ``flow_source_id``
``deleted``
``sources/created|...``     ``TamsSourceCreated`` ...   ``changed_source_id``, ``member``
(a source is watched)       ``TamsSourceWatched``       —
(tick: no new media)        ``TamsSourceIdle``          ``idle_kind``, ``head``, ...
(tick: snapshot is old)     ``TamsRenditionsRefreshDue`` —
==========================  ==========================  ==============================

Each event concerns ONE asset (``asset_id``, the watched source's asset): a delivery
whose flow or Source belongs to several watched sources is one event per watched source.
Every event goes through :func:`shared_utilities.events.publish_ordered_events` with
``event_group_id = {connector_id}:{source_ref}`` and a deterministic
``deduplication_id`` (:func:`delivery_key`, :func:`observation_key`, ...), so the move
to an ordered bus changes that helper alone.

Metrics (EMF, the connectors' namespace, dimension ``ConnectorId`` plus a bounded
``Kind``): ``TamsEventsPublished{Kind}`` per event published, ``TamsEventsFannedOut`` per
delivery that matched more than one watched source and ``TamsEventsUnmatched`` per hint
that matched none.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, make_dataclass
from datetime import UTC, datetime
from functools import cache
from typing import Any

from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.events import OrderedEnvelope, OrderedEvent, publish_ordered_events

CONNECTOR_TYPE = "tams"
PROVIDER = "tams"

#: The TAMS store event type -> its Media Lake event.
STORE_EVENTS = {
    "flows/segments_added": EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
    "flows/segments_deleted": EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
    "flows/created": EventTypes.TAMS_FLOW_CREATED,
    "flows/updated": EventTypes.TAMS_FLOW_UPDATED,
    "flows/deleted": EventTypes.TAMS_FLOW_DELETED,
    "sources/created": EventTypes.TAMS_SOURCE_CREATED,
    "sources/updated": EventTypes.TAMS_SOURCE_UPDATED,
    "sources/deleted": EventTypes.TAMS_SOURCE_DELETED,
}
#: The catalogue events: a flow or Source changed. Each asks for a rendition refresh.
CATALOGUE_TYPES = frozenset(t for t in STORE_EVENTS if not t.startswith("flows/segments_"))
#: Every event this connector publishes (the worker role's ``events:detail-type`` list).
DETAIL_TYPES = (
    *STORE_EVENTS.values(),
    EventTypes.TAMS_SOURCE_WATCHED,
    EventTypes.TAMS_SOURCE_IDLE,
    EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
)

#: ``observed_by``: what made the event.
DELIVERY = "delivery"
POLL = "poll"
SWEEP = "sweep"
TICK = "tick"
WATCH = "watch"
REPUBLISH = "republish"
RELEASE = "release"

#: The five fields of an ingress hint (``Hint.to_wire``), the only ones a ``tams.hint/1``
#: payload carries: ids, a timestamp and a timerange, never a URL, key or header.
HINT_FIELDS = ("eventType", "eventTimestamp", "flowId", "sourceId", "timerange")

#: Payload fields that are left out rather than sent as ``null`` (the schemas type them
#: without ``null``); every other payload field is sent, ``null`` included.
OMIT_WHEN_NONE = frozenset(
    {"segment_timerange", "deleted_timerange", "removed", "reprocess_from", "report_interval"}
)

TAMS_EVENTS_PUBLISHED = "TamsEventsPublished"
TAMS_EVENTS_FANNED_OUT = "TamsEventsFannedOut"
TAMS_EVENTS_UNMATCHED = "TamsEventsUnmatched"


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def ns_of(moment: datetime) -> int:
    """A wall-clock instant in Unix nanoseconds (an observation's key part)."""
    return int(moment.timestamp() * 1_000_000) * 1000


def group_id(connector_id: str, source_ref: str) -> str:
    """The ordering key: one group per watched source, so per asset."""
    return f"{connector_id}:{source_ref}"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def delivery_key(delivery_id: str, asset_id: str, detail_type: str) -> str:
    """A delivery's key: one per delivery and asset, the same on every redelivery."""
    return _sha(f"{delivery_id}:{asset_id}:{detail_type}")


def observation_key(
    connector_id: str, source_ref: str, detail_type: str, subject: str, observed_ns: int
) -> str:
    """A poll's, sweep's or tick's key: the event's subject (a flow or Source id, or
    ``-``) is part of it, so two flows that appeared in one poll give two keys."""
    return _sha(f"{connector_id}:{source_ref}:{detail_type}:{subject}:{observed_ns}")


def watch_key(connector_id: str, source_ref: str, watched_at: str) -> str:
    return _sha(f"{connector_id}:{source_ref}:watch:{watched_at}")


def request_key(request_id: str, asset_id: str) -> str:
    """An operator's republish: one per request and asset."""
    return _sha(f"{request_id}:{asset_id}")


@dataclass(frozen=True)
class Envelope:
    """What every TAMS event of one connector and source shares."""

    tenant_id: str
    connector_id: str
    asset_id: str
    source_ref: str
    store: str
    mode: str


@dataclass
class Pending:
    """One event to publish, and what the caller does with its outcome."""

    detail_type: str
    detail: dict[str, Any]
    deduplication_id: str
    source_ref: str
    #: Set by :func:`publish`: whether EventBridge accepted it.
    published: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


def build(
    detail_type: str,
    envelope: Envelope,
    *,
    tams_event_type: str | None,
    observed_by: str,
    observed_at: datetime,
    deduplication_id: str,
    delivery_id: str | None = None,
    received_at: str | None = None,
    provider_payload: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any] | None = None,
) -> Pending:
    """One event's ``detail`` (:data:`OMIT_WHEN_NONE` fields are left out when absent)."""
    detail: dict[str, Any] = {
        "tenant_id": envelope.tenant_id,
        "connector_id": envelope.connector_id,
        "connector_type": CONNECTOR_TYPE,
        "provider": PROVIDER,
        "tams_event_type": tams_event_type,
        "asset_id": envelope.asset_id,
        "source_ref": envelope.source_ref,
        "store": envelope.store,
        "mode": envelope.mode,
        "observed_by": observed_by,
        "observed_at": iso(observed_at),
        "delivery_id": delivery_id,
    }
    if received_at:
        detail["received_at"] = received_at
    if provider_payload is not None:
        detail["provider_payload"] = dict(provider_payload)
    for key, value in (payload or {}).items():
        if value is not None or key not in OMIT_WHEN_NONE:
            detail[key] = value
    return Pending(
        detail_type=detail_type,
        detail=detail,
        deduplication_id=deduplication_id,
        source_ref=envelope.source_ref,
    )


def hint_payload(hint: Mapping[str, Any]) -> dict[str, Any]:
    """``tams.hint/1``: the five hint fields only."""
    return {
        "provider": PROVIDER,
        "schema": "tams.hint/1",
        "data": {name: hint.get(name) for name in HINT_FIELDS},
    }


def poll_payload(flow_ids: Iterable[str], head_flow_id: str | None) -> dict[str, Any]:
    """``tams.poll/1``: what a poll or sweep read."""
    return {
        "provider": PROVIDER,
        "schema": "tams.poll/1",
        "data": {"flow_ids": list(dict.fromkeys(flow_ids))[:64], "head_flow_id": head_flow_id},
    }


@cache
def _event_class(detail_type: str, names: tuple[str, ...]) -> type:
    """A dataclass with exactly ``names`` (so an absent optional field is left out of the
    event's ``detail``) on top of the ordered envelope."""
    return make_dataclass(
        detail_type,
        [
            ("source", str, field(default=EventSources.CONNECTORS)),
            ("detail_type", str, field(default=detail_type)),
            *((name, Any, field(default=None)) for name in names),
        ],
        bases=(OrderedEnvelope,),
    )


def _ordered(pending: Pending) -> OrderedEvent:
    detail = {
        k: v for k, v in pending.detail.items() if k not in ("event_group_id", "deduplication_id")
    }
    cls = _event_class(pending.detail_type, tuple(detail))
    event = cls(**detail)
    return OrderedEvent(
        event=event,
        event_group_id=group_id(detail["connector_id"], detail["source_ref"]),
        deduplication_id=pending.deduplication_id,
    )


def publish(
    pendings: list[Pending],
    *,
    publisher: Callable[[list[OrderedEvent]], list[str | None]] = publish_ordered_events,
    metrics: EventMetrics | None = None,
) -> bool:
    """Publish ``pendings`` (each one entry); mark each, count the accepted ones by kind
    and answer whether every one was accepted. Never raises: a transport failure is a
    failed entry."""
    if not pendings:
        return True
    try:
        answers = publisher([_ordered(p) for p in pendings])
    except Exception:  # noqa: BLE001 — answered as failed entries, retried by the caller
        answers = [None] * len(pendings)
    for pending, answer in zip(pendings, answers, strict=False):
        pending.published = answer is not None
        if pending.published and metrics is not None:
            metrics.published(pending.detail_type)
    return all(p.published for p in pendings)


class EventMetrics:
    """``TamsEventsPublished{Kind}``, ``TamsEventsFannedOut``, ``TamsEventsUnmatched``."""

    def __init__(self, connector_id: str, *, namespace: str, write: Callable[[str], None]) -> None:
        self.connector_id = connector_id
        self.namespace = namespace
        self._write = write

    def _emit(self, name: str, value: int, **dimensions: str) -> None:
        try:
            document = {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": self.namespace,
                            "Dimensions": [["ConnectorId", *dimensions]],
                            "Metrics": [{"Name": name, "Unit": "Count"}],
                        }
                    ],
                },
                "ConnectorId": self.connector_id,
                **dimensions,
                name: value,
            }
            self._write(json.dumps(document, separators=(",", ":")))
        except Exception:  # noqa: BLE001 — a metric never breaks the worker
            return

    def published(self, detail_type: str) -> None:
        if detail_type in DETAIL_TYPES:
            self._emit(TAMS_EVENTS_PUBLISHED, 1, Kind=detail_type)

    def fanned_out(self) -> None:
        self._emit(TAMS_EVENTS_FANNED_OUT, 1)

    def unmatched(self) -> None:
        self._emit(TAMS_EVENTS_UNMATCHED, 1)


def _stdout(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def metrics_for(live_metrics: Any) -> EventMetrics:
    """The event metrics beside a worker's live-source metrics (same namespace, writer)."""
    return EventMetrics(
        str(getattr(live_metrics, "connector_id", "")),
        namespace=str(getattr(live_metrics, "namespace", "MediaLake/Connectors")),
        write=getattr(live_metrics, "_write", None) or _stdout,
    )
