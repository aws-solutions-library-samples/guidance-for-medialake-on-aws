"""Realtime messages of the relay — pure Python, no AWS imports.

The relay turns table-stream records into ``RealtimePublishRequested`` messages on the platform
transport. A service never publishes (design: Realtime).

Two channels, with different promises:

``collections:collection:{id}``
    Subscribed per collection, access-checked at subscribe and dropped when access falls below
    viewer (``CollectionAccessChanged``). Three message types, each ``{"collectionId": id}``
    and nothing else: the id is the channel the subscriber already named. No name, no count, no
    item id, no rule id, no state. The message says *that* something changed; the subscriber
    reads what, through the API, under the access it holds.

    =====================================  =============================================
    ``collections.membership_changed``     an item was added to or removed from the set
    ``collections.order_changed``          a present item moved
    ``collections.rule_state_changed``     a rule's state or version changed
    =====================================  =============================================

``collections:tenant:{tenant}``
    Every member of the tenant may subscribe. It carries one message, ``collections.refresh``
    with the payload ``{"hint": "refresh"}``: no id, name or count, because the subscriber
    may not be allowed to read the collection that changed.

**Coalescing.** A batch of stream records produces at most one message per collection and type,
and one tenant hint per tenant, however many records it holds. A 250-item add is one message.

**Ids** are hashes of the collection (or tenant) and the last record of the batch that
contributed, so a redelivered batch republishes the same ids.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from domain.events import DomainEvent, stable_event_id

from shared_utilities.event_constants import EventTypes

REALTIME_DETAIL_TYPE = EventTypes.REALTIME_PUBLISH_REQUESTED

MEMBERSHIP_CHANGED = "collections.membership_changed"
ORDER_CHANGED = "collections.order_changed"
RULE_STATE_CHANGED = "collections.rule_state_changed"
REFRESH = "collections.refresh"

#: What a stream record can signal, in the order the messages are built.
SIGNAL_MEMBERSHIP = "membership"
SIGNAL_ORDER = "order"
SIGNAL_RULE_STATE = "rule_state"
SIGNAL_TENANT = "tenant"

_COLLECTION_MESSAGES = (
    (SIGNAL_MEMBERSHIP, MEMBERSHIP_CHANGED),
    (SIGNAL_ORDER, ORDER_CHANGED),
    (SIGNAL_RULE_STATE, RULE_STATE_CHANGED),
)

#: The whole payload of the tenant hint.
REFRESH_PAYLOAD = {"hint": "refresh"}


def collection_channel(collection_id: str) -> str:
    return f"collections:collection:{collection_id}"


def tenant_channel(tenant_id: str) -> str:
    return f"collections:tenant:{tenant_id}"


@dataclass(frozen=True)
class Signalled:
    """What one stream record signals (the part of ``Classified`` the coalescer reads)."""

    sequence: str
    tenant_id: str
    collection_id: str
    timestamp: str
    signals: frozenset[str]


def _message(
    tenant_id: str,
    timestamp: str,
    *,
    channel: str,
    message_type: str,
    payload: dict[str, str],
    coalesce_key: str,
    identity: str,
    sequence: str,
) -> DomainEvent:
    return DomainEvent(
        detail_type=REALTIME_DETAIL_TYPE,
        detail={
            "event_id": stable_event_id(identity, sequence, message_type),
            "tenant_id": tenant_id,
            "timestamp": timestamp,
            "channels": [channel],
            "message_type": message_type,
            "payload": payload,
            "coalesce_key": coalesce_key,
        },
    )


def coalesce(records: Sequence[Signalled]) -> list[DomainEvent]:
    """The realtime messages of a batch: one per collection and type, one hint per tenant."""
    last_by_collection: dict[tuple[str, str, str], Signalled] = {}
    last_by_tenant: dict[str, Signalled] = {}
    for record in records:
        for signal in record.signals:
            if signal == SIGNAL_TENANT:
                last_by_tenant[record.tenant_id] = record
            else:
                last_by_collection[(record.tenant_id, record.collection_id, signal)] = record

    out: list[DomainEvent] = []
    for (tenant_id, collection_id, signal), record in last_by_collection.items():
        message_type = dict(_COLLECTION_MESSAGES)[signal]
        out.append(
            _message(
                tenant_id,
                record.timestamp,
                channel=collection_channel(collection_id),
                message_type=message_type,
                payload={"collectionId": collection_id},
                coalesce_key=collection_id,
                identity=f"{tenant_id}|{collection_id}|realtime",
                sequence=record.sequence,
            )
        )
    for tenant_id, record in last_by_tenant.items():
        out.append(
            _message(
                tenant_id,
                record.timestamp,
                channel=tenant_channel(tenant_id),
                message_type=REFRESH,
                payload=dict(REFRESH_PAYLOAD),
                coalesce_key=tenant_id,
                identity=f"{tenant_id}|realtime",
                sequence=record.sequence,
            )
        )
    return out
