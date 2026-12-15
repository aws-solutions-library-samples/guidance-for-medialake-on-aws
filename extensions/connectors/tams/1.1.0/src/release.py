"""``release`` — a source is no longer watched: its asset's timeline ends where it is.

Sent (asynchronously) by the connectors API after ``DELETE /connectors/{id}/sources/{ref}``.
Nothing publishes about an unwatched source, so an open timeline would read as live,
then stalled, forever. 1.0.0 writes no timeline itself (the Default TAMS Pipeline does):
the release then publishes ``TamsSourceIdle {idle_kind:
complete}`` with the last published head (``observed_by: release``), which the pipeline
applies as it applies the tick's ``complete``: the asset ends at that head and an open
derived range closes there. The state row records the same ``end``.

Skipped, without a write, when the source is watched again (the release lost a race
with a re-watch), was never registered or never had a head, or is already complete. A
refused publish is answered as an error (the connectors API logs it; the asset stays
open) and leaves the row as it was.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import tams_events as ev
from aws_lambda_powertools import Logger
from errors import WorkerError
from shared_utilities.event_constants import EventTypes
from state import WATCHING, SourceState, load_source, load_state, update_state

logger = Logger(service="tams-connector", child=True)


def release(
    source_ref: str,
    *,
    table: Any,
    pk: str,
    tenant_id: str,
    connector_id: str,
    mode: str,
    report_interval: int,
    now: datetime,
    metrics: ev.EventMetrics | None = None,
    publisher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Publish the unwatched source's ``complete``; answer what was done."""
    row = load_source(table, pk, source_ref)
    if row and str(row.get("status") or "") == WATCHING:
        return {"sourceRef": source_ref, "skipped": "watched"}
    state = load_state(table, pk, source_ref)
    if not state.asset_id or not state.store or state.head is None:
        return {"sourceRef": source_ref, "skipped": "never observed"}
    if state.end is not None:
        return {"sourceRef": source_ref, "skipped": "complete", "end": str(state.end)}
    pending = ev.build(
        EventTypes.TAMS_SOURCE_IDLE,
        ev.Envelope(
            tenant_id=tenant_id,
            connector_id=connector_id,
            asset_id=state.asset_id,
            source_ref=source_ref,
            store=state.store,
            mode=mode,
        ),
        tams_event_type=None,
        observed_by=ev.RELEASE,
        observed_at=now,
        deduplication_id=ev.observation_key(
            connector_id, source_ref, EventTypes.TAMS_SOURCE_IDLE, "release", state.head
        ),
        payload={
            "idle_kind": "complete",
            "idle_since": state.segments_updated or state.head_moved_at or ev.iso(now),
            "head": str(state.head),
            "report_interval": report_interval,
        },
    )
    kwargs: dict[str, Any] = {"metrics": metrics}
    if publisher is not None:
        kwargs["publisher"] = publisher
    if not ev.publish([pending], **kwargs):
        logger.warning("Source release not published", extra={"source_ref": source_ref})
        raise WorkerError(502, "EVENT_PUBLISH_FAILED", "The release could not be published")

    def decide(s: SourceState) -> tuple[dict[str, Any], None]:
        return ({"end": s.head} if s.end is None and s.head is not None else {}), None

    update_state(table, pk, source_ref, decide, state=state)
    logger.info("Source released", extra={"source_ref": source_ref, "asset_id": state.asset_id})
    return {"sourceRef": source_ref, "assetId": state.asset_id, "end": str(state.head)}
