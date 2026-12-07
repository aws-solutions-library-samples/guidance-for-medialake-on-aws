"""The built-in queues and filters every tenant has.

Ensured on write, like ``system_types``: every path that needs one (creating a review,
listing queues or filters, the events worker) calls these, so a fresh tenant never
fails on a missing queue and an existing tenant needs no backfill. Writes are
conditional (``create_*`` returns False when the row exists), so an admin's edits to a
system queue's members, lease or grace survive.

Seeded queues have no members: only admins see them until someone is added.
"""

from __future__ import annotations

from typing import Protocol

from domain.models import (
    Filter,
    FilterAssignee,
    FilterCriteria,
    FilterVisibility,
    Queue,
)

GENERAL_QUEUE_ID = "general"
IDENTITY_QUEUE_ID = "identity"

#: ``(queue_id, name, description)``.
SYSTEM_QUEUES: tuple[tuple[str, str, str], ...] = (
    (GENERAL_QUEUE_ID, "General", "Reviews whose type names no other queue."),
    (IDENTITY_QUEUE_ID, "Identity", "Naming people and deciding whether two people are one."),
)
SYSTEM_QUEUE_IDS: frozenset[str] = frozenset(q[0] for q in SYSTEM_QUEUES)

MY_REVIEWS_FILTER_ID = "my-reviews"
ALL_REVIEWS_FILTER_ID = "all-reviews"
SYSTEM_FILTER_IDS: frozenset[str] = frozenset({MY_REVIEWS_FILTER_ID, ALL_REVIEWS_FILTER_ID})


class QueueStore(Protocol):
    def get_queue(self, tenant_id: str, queue_id: str) -> Queue | None: ...

    def create_queue(self, queue: Queue) -> bool: ...


class FilterStore(Protocol):
    def create_filter(self, flt: Filter) -> bool: ...


def ensure_system_queue(
    store: QueueStore, tenant_id: str, queue_id: str, now_iso: str
) -> Queue | None:
    """The system queue ``queue_id``, written if missing; None if it is not a system id."""
    existing = store.get_queue(tenant_id, queue_id)
    if existing is not None or queue_id not in SYSTEM_QUEUE_IDS:
        return existing
    name, description = next((n, d) for q, n, d in SYSTEM_QUEUES if q == queue_id)
    store.create_queue(
        Queue(
            queue_id=queue_id,
            tenant_id=tenant_id,
            name=name,
            description=description,
            is_system=True,
            created_at=now_iso,
            updated_at=now_iso,
        )
    )
    return store.get_queue(tenant_id, queue_id)


def ensure_system_queues(store: QueueStore, tenant_id: str, now_iso: str) -> None:
    for queue_id, _, _ in SYSTEM_QUEUES:
        ensure_system_queue(store, tenant_id, queue_id, now_iso)


def ensure_system_filters(store: FilterStore, tenant_id: str, now_iso: str) -> None:
    """My reviews (assigned to the caller) and All reviews (admins)."""
    for filter_id, name, assignee in (
        (MY_REVIEWS_FILTER_ID, "My reviews", FilterAssignee.ME),
        (ALL_REVIEWS_FILTER_ID, "All reviews", FilterAssignee.ANY),
    ):
        store.create_filter(
            Filter(
                filter_id=filter_id,
                tenant_id=tenant_id,
                name=name,
                criteria=FilterCriteria(assignee=assignee),
                visibility=FilterVisibility.SHARED,
                is_system=True,
                created_at=now_iso,
                updated_at=now_iso,
            )
        )
