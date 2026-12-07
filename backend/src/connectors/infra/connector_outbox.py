"""Record connector lifecycle events with the write that causes them, then publish them.

The connectors domain's use of ``shared_utilities.outbox``: the repository adds each
event's outbox row (the ``connector-outbox`` table) to the same transaction as the
connector change; after the commit the route publishes the events as recorded and
clears their rows. What the bus does not accept stays for the connectors outbox sweep.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from domain.lifecycle_events import SOURCE, connector_event_detail

from shared_utilities.events import prepare_detail
from shared_utilities.outbox import OutboxEntry, entry_for_prepared, publish_and_clear


def record(
    detail_type: str,
    connector: Mapping[str, Any],
    *,
    performed_by: str,
    correlation_id: str = "",
    extra: Mapping[str, Any] | None = None,
) -> OutboxEntry:
    """An outbox entry for one lifecycle event about ``connector`` (its state after)."""
    detail = connector_event_detail(
        detail_type,
        connector,
        performed_by=performed_by,
        correlation_id=correlation_id,
        extra=extra,
    )
    prepared = prepare_detail(SOURCE, detail_type, detail, tenant_id=str(connector["tenant_id"]))
    return entry_for_prepared(prepared)


def publish(entries: list[OutboxEntry]) -> int:
    """Publish committed entries and clear them; returns how many await the sweep."""
    return publish_and_clear(list(entries or []))
