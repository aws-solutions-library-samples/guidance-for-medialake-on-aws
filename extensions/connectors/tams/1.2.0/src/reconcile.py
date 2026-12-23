"""``reconcile`` — the tick's work on one watched source.

The tick (every ``pollIntervalMinutes`` in poll mode, every ``reconcileIntervalMinutes``
in webhook mode) invokes this once per watched source. In order:

1. **Store reads.** Poll mode: the poller (:mod:`poller`). It publishes at most one
   ``TamsFlowSegmentsAdded`` (when its head is later than the stored one) and one
   ``TamsFlowSegmentsDeleted`` (when its available start is later than the stored
   ``available_from``) for the poll, plus one ``TamsFlowCreated`` / ``TamsFlowDeleted`` /
   ``TamsFlowUpdated`` per top-level flow that appeared, disappeared or changed between
   growing and stopped since the last poll. Webhook mode: the **missed-segment sweep**,
   the same media reads in every webhook row state (``active``, ``repairing``,
   ``degraded``), publishing a media event only when the store is ahead of the stored
   value and never a catalogue event. Either way the stored value is raised in the same
   conditional write, so a delivery processed afterwards for the same segment gives
   ``head_moved: false``. A failed read records ``error {origin: store_read}`` and one
   more ``failure_count``; a clean one clears that origin and stamps ``succeeded_at``.
2. **Idle.** After the reads, so a ``complete`` carries the true head: a source with no
   new media for the quiet window, ``max(120 s, 2 × report_interval)``, gets one
   ``TamsSourceIdle {quiet}`` per tick until it has been quiet for
   ``completeAfterSeconds``, then one ``{complete}`` (which sets ``end = head``); the
   next head move removes ``end``. "No new media" is measured from the store's
   ``segments_updated`` when known, else from when the connector last saw the head move.
3. **Refresh due.** ``TamsRenditionsRefreshDue`` when ``renditions_requested_at`` is
   older than ``renditionRefreshMinutes`` (60 webhook / 10 poll by default); it resets
   ``renditions_requested_at``.
4. **Status.** ``observed_at``, ``report_interval`` (the tick interval), ``clock`` and
   ``clock_offset_seconds`` (the store-clock settings) on every tick,
   so connector health sees a quiet webhook source as observed. In webhook mode the
   outcome of the newest store webhook check is copied to the source's ``error``
   (``origin: webhook_check``), and a clean check clears only that origin.

``report_interval`` on ``TamsFlowSegmentsAdded`` and ``TamsSourceIdle`` is the interval at
which the source's head is reported: 60 s while deliveries move it, the reconciliation
interval while the store webhook row is ``degraded``, and the poll interval in poll mode.

A publish that fails records ``error {code: EVENT_PUBLISH_FAILED, origin: publish}`` and
undoes the raise it was built from while the row still holds it (:meth:`Job._roll_back`),
so the next tick finds the store ahead again and publishes it then.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import tams_events as ev
from aws_lambda_powertools import Logger
from config import Settings, effective_rendition_refresh_minutes
from poller import MediaRead, read_media
from shared_utilities.event_constants import EventTypes
from state import (
    DEGRADED,
    PUBLISH,
    STORE_READ,
    WEBHOOK_CHECK,
    SourceState,
    WebhookRow,
    cleared,
    failed,
    load_state,
    update_state,
)

logger = Logger(service="tams-connector", child=True)

#: ``report_interval`` on the media events while deliveries move the head.
WEBHOOK_REPORT_INTERVAL_SECONDS = 60
#: The quiet window's floor: the timeline route's own stall floor plus one segment.
QUIET_FLOOR_SECONDS = 120
EVENT_PUBLISH_FAILED = "EVENT_PUBLISH_FAILED"


def event_report_interval(settings: Settings, *, webhook: bool, row: WebhookRow | None) -> int:
    """How often the source's head is reported (the media events' ``report_interval``)."""
    if not webhook:
        return settings.poll_interval_minutes * 60
    if row is not None and row.state == DEGRADED:
        return settings.reconcile_interval_minutes * 60
    return WEBHOOK_REPORT_INTERVAL_SECONDS


def tick_interval(settings: Settings, *, webhook: bool) -> int:
    """The tick's interval in seconds (``report_interval`` on the state row)."""
    minutes = settings.reconcile_interval_minutes if webhook else settings.poll_interval_minutes
    return minutes * 60


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass
class Job:
    """One tick's work on one source; the worker's collaborators are passed in."""

    table: Any
    pk: str
    settings: Settings
    tenant_id: str
    connector_id: str
    webhook: bool
    row: WebhookRow | None
    now: datetime
    store: Callable[[], tuple[Any, str]]
    store_error: Callable[[BaseException], Any]
    metrics: ev.EventMetrics | None = None
    publisher: Callable[..., Any] | None = None

    @property
    def mode(self) -> str:
        return "webhook" if self.webhook else "poll"

    def _publish(self, pendings: list[ev.Pending]) -> bool:
        kwargs: dict[str, Any] = {"metrics": self.metrics}
        if self.publisher is not None:
            kwargs["publisher"] = self.publisher
        return ev.publish(pendings, **kwargs)

    def _envelope(self, state: SourceState) -> ev.Envelope:
        return ev.Envelope(
            tenant_id=self.tenant_id,
            connector_id=self.connector_id,
            asset_id=str(state.asset_id),
            source_ref=state.source_ref,
            store=str(state.store or ""),
            mode=self.mode,
        )

    # ------------------------------------------------------------------ run

    def run(self, source_ref: str) -> dict[str, Any]:
        state = load_state(self.table, self.pk, source_ref)
        result: dict[str, Any] = {"sourceRef": source_ref}
        if not state.asset_id or not state.store:
            # Not registered yet (the watch's registration failed or is still running):
            # nothing to publish about, but the row is stamped so health sees the tick.
            self._stamp(state, published_ok=None)
            result["skipped"] = "not registered"
            return result
        state, published = self._reads(state, result)
        state, idle_ok = self._idle(state, result)
        state, due_ok = self._refresh_due(state, result)
        oks = [ok for ok in (published, idle_ok, due_ok) if ok is not None]
        self._stamp(state, published_ok=all(oks) if oks else None)
        return result

    # ---------------------------------------------------------------- reads

    def _reads(self, state: SourceState, result: dict[str, Any]) -> tuple[SourceState, bool | None]:
        if not state.playing_flow_ids:
            result["reads"] = "no playing flows"
            return state, None
        try:
            client, _endpoint = self.store()
            read = read_media(
                client,
                state.source_ref,
                state.playing_flow_ids,
                now=self.now,
                complete_after_seconds=self.settings.complete_after_seconds,
            )
        except Exception as exc:  # noqa: BLE001 — recorded on the row, never raised
            error = self.store_error(exc)
            logger.warning(
                "Source read failed", extra={"source_ref": state.source_ref, "code": error.code}
            )
            state, _ = update_state(
                self.table,
                self.pk,
                state.source_ref,
                lambda s: (failed(s, error.code, error.message, STORE_READ), None),
                state=state,
            )
            result["reads"] = error.code
            return state, None
        observed_ns = ev.ns_of(self.now)
        state, pendings = update_state(
            self.table,
            self.pk,
            state.source_ref,
            lambda s: self._media_changes(s, read, observed_ns),
            state=state,
        )
        if not pendings:
            result["reads"] = "current"
            return state, None
        ok = self._publish(pendings)
        result["published"] = [p.detail_type for p in pendings if p.published]
        if not ok:
            state = self._roll_back(state, pendings)
        return state, ok

    def _roll_back(self, state: SourceState, pendings: list[ev.Pending]) -> SourceState:
        """Undo the raise of each value whose event was not published, while the row
        still holds what this tick wrote (no delivery raised it since), so the next tick
        reads the store ahead of the row again and publishes it then."""
        undo = [p.meta for p in pendings if not p.published and p.meta]

        def decide(s: SourceState) -> tuple[dict[str, Any], None]:
            changes: dict[str, Any] = {}
            for meta in undo:
                for name, (ours, before) in meta.items():
                    if getattr(s, name) == ours:
                        changes[name] = before
            return changes, None

        state, _ = update_state(self.table, self.pk, state.source_ref, decide, state=state)
        return state

    def _media_changes(
        self, state: SourceState, read: MediaRead, observed_ns: int
    ) -> tuple[dict[str, Any], list[ev.Pending]]:
        """The write after a poll or sweep, and the events it publishes. A value the
        store is ahead on is raised in the same write the event is built from."""
        now = ev.iso(self.now)
        changes: dict[str, Any] = {**cleared(state, STORE_READ, now=now)}
        pendings: list[ev.Pending] = []
        envelope = self._envelope(state)
        observed_by = ev.SWEEP if self.webhook else ev.POLL
        report = event_report_interval(self.settings, webhook=self.webhook, row=self.row)
        updated = read.segments_updated
        stored_updated = _parse(state.segments_updated)
        if updated is not None and (stored_updated is None or updated > stored_updated):
            changes["segments_updated"] = ev.iso(updated)
            stored_updated = updated
        head = state.head
        available = state.available_from
        if read.head is not None and (head is None or read.head > head):
            head = read.head
            changes.update(head=head, head_delivery=None, head_moved_at=now, end=None)
            if self.settings.create_derived_asset_sources and state.write_since is None:
                changes["write_since"] = head
            subject = state.playing_flow_ids[0]
            added = len(pendings)
            pendings.append(
                ev.build(
                    EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
                    envelope,
                    tams_event_type="flows/segments_added",
                    observed_by=observed_by,
                    observed_at=self.now,
                    deduplication_id=ev.observation_key(
                        self.connector_id,
                        state.source_ref,
                        EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
                        subject,
                        observed_ns,
                    ),
                    provider_payload=ev.poll_payload(read.flows_with_media, read.head_flow_id),
                    payload={
                        "flow_id": subject,
                        "head": str(head),
                        "head_moved": True,
                        "available_from": None if available is None else str(available),
                        "segments_updated": None
                        if stored_updated is None
                        else ev.iso(stored_updated),
                        "report_interval": report,
                    },
                )
            )
            pendings[added].meta = {
                "head": (head, state.head),
                "head_moved_at": (now, state.head_moved_at),
                "end": (None, state.end),
            }
        if not self.settings.create_derived_asset_sources and state.write_since is not None:
            changes["write_since"] = None
        if read.available_start is not None and (
            available is None or read.available_start > available
        ):
            previous = available
            available = read.available_start
            changes.update(
                available_from=available,
                available_from_previous=previous,
                available_from_delivery=None,
            )
            subject = read.available_flow_id or state.playing_flow_ids[0]
            deleted = len(pendings)
            pendings.append(
                ev.build(
                    EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
                    envelope,
                    tams_event_type="flows/segments_deleted",
                    observed_by=observed_by,
                    observed_at=self.now,
                    deduplication_id=ev.observation_key(
                        self.connector_id,
                        state.source_ref,
                        EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
                        subject,
                        observed_ns,
                    ),
                    provider_payload=ev.poll_payload(read.flows_with_media, read.head_flow_id),
                    payload={
                        "flow_id": subject,
                        "available_from": str(available),
                        "available_from_moved": True,
                        "removed": {
                            "start": str(previous if previous is not None else available),
                            "end": str(available),
                        },
                    },
                )
            )
            pendings[deleted].meta = {
                "available_from": (available, previous),
                "available_from_previous": (previous, state.available_from_previous),
            }
        if not self.webhook:
            pendings.extend(self._catalogue(state, read, envelope, observed_ns, changes))
        return changes, pendings

    def _catalogue(
        self,
        state: SourceState,
        read: MediaRead,
        envelope: ev.Envelope,
        observed_ns: int,
        changes: dict[str, Any],
    ) -> list[ev.Pending]:
        """Poll mode: one catalogue event per top-level flow that appeared, disappeared
        or changed class. The first poll after registration only records the roots."""
        if read.roots != state.poll_roots:
            changes["poll_roots"] = dict(read.roots)
        if not state.poll_roots:
            return []
        pendings: list[ev.Pending] = []
        before, after = state.poll_roots, read.roots
        for flow_id in sorted(set(before) | set(after)):
            if flow_id not in before:
                tams_type = "flows/created"
            elif flow_id not in after:
                tams_type = "flows/deleted"
            elif before[flow_id] != after[flow_id]:
                tams_type = "flows/updated"
            else:
                continue
            detail_type = ev.STORE_EVENTS[tams_type]
            pendings.append(
                ev.build(
                    detail_type,
                    envelope,
                    tams_event_type=tams_type,
                    observed_by=ev.POLL,
                    observed_at=self.now,
                    deduplication_id=ev.observation_key(
                        self.connector_id, state.source_ref, detail_type, flow_id, observed_ns
                    ),
                    provider_payload=ev.poll_payload([flow_id], read.head_flow_id),
                    payload={"flow_id": flow_id, "flow_source_id": state.source_ref},
                )
            )
        if pendings:
            changes["renditions_requested_at"] = ev.iso(self.now)
            # Undone with the first catalogue event that fails, so the next poll sees the
            # same change again.
            for pending in pendings:
                pending.meta = {"poll_roots": (dict(after), dict(before))}
        return pendings

    # ----------------------------------------------------------------- idle

    def _idle(self, state: SourceState, result: dict[str, Any]) -> tuple[SourceState, bool | None]:
        if state.head is None or state.end is not None:
            return state, None
        since = _parse(state.segments_updated) or _parse(state.head_moved_at)
        if since is None:
            return state, None
        report = event_report_interval(self.settings, webhook=self.webhook, row=self.row)
        quiet_after = max(QUIET_FLOOR_SECONDS, 2 * report)
        age = (self.now - since).total_seconds()
        if age < quiet_after:
            return state, None
        kind = "complete" if age >= self.settings.complete_after_seconds else "quiet"
        observed_ns = ev.ns_of(self.now)

        def decide(s: SourceState) -> tuple[dict[str, Any], ev.Pending | None]:
            if s.head is None or s.end is not None:
                return {}, None
            pending = ev.build(
                EventTypes.TAMS_SOURCE_IDLE,
                self._envelope(s),
                tams_event_type=None,
                observed_by=ev.TICK,
                observed_at=self.now,
                deduplication_id=ev.observation_key(
                    self.connector_id, s.source_ref, EventTypes.TAMS_SOURCE_IDLE, "-", observed_ns
                ),
                payload={
                    "idle_kind": kind,
                    "idle_since": ev.iso(since),
                    "head": str(s.head),
                    "report_interval": report,
                },
            )
            return ({"end": s.head} if kind == "complete" else {}), pending

        if kind == "complete":
            # The end is written before the event goes out; a failed publish removes it
            # again so the next tick publishes ``complete`` once more.
            state, pending = update_state(
                self.table, self.pk, state.source_ref, decide, state=state
            )
        else:
            _changes, pending = decide(state)
        if pending is None:
            return state, None
        ok = self._publish([pending])
        if not ok and kind == "complete":
            state, _ = update_state(
                self.table,
                self.pk,
                state.source_ref,
                lambda s: ({"end": None} if s.end is not None else {}, None),
                state=state,
            )
        result["idle"] = kind
        return state, ok

    # ---------------------------------------------------------- refresh due

    def _refresh_due(
        self, state: SourceState, result: dict[str, Any]
    ) -> tuple[SourceState, bool | None]:
        minutes = effective_rendition_refresh_minutes(self.settings, self.webhook)
        asked = _parse(state.renditions_requested_at)
        if asked is not None and self.now - asked < timedelta(minutes=minutes):
            return state, None
        observed_ns = ev.ns_of(self.now)
        pending = ev.build(
            EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
            self._envelope(state),
            tams_event_type=None,
            observed_by=ev.TICK,
            observed_at=self.now,
            deduplication_id=ev.observation_key(
                self.connector_id,
                state.source_ref,
                EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
                "-",
                observed_ns,
            ),
        )
        ok = self._publish([pending])
        if ok:
            state, _ = update_state(
                self.table,
                self.pk,
                state.source_ref,
                lambda _s: ({"renditions_requested_at": ev.iso(self.now)}, None),
                state=state,
            )
            result["refreshDue"] = True
        return state, ok

    # --------------------------------------------------------------- status

    def _stamp(self, state: SourceState, *, published_ok: bool | None) -> None:
        now = ev.iso(self.now)
        interval = tick_interval(self.settings, webhook=self.webhook)
        row = self.row

        def decide(s: SourceState) -> tuple[dict[str, Any], None]:
            changes: dict[str, Any] = {"observed_at": now}
            if s.report_interval != interval:
                changes["report_interval"] = interval
            # The store-clock settings, so a change reaches every watched source within
            # a tick: the TAMS pipelines' nodes cut the hours and write the timeline's
            # clock from what this row says.
            if s.clock != self.settings.clock_kind:
                changes["clock"] = self.settings.clock_kind
            if s.clock_offset_seconds != self.settings.clock_offset_seconds:
                changes["clock_offset_seconds"] = self.settings.clock_offset_seconds
            if self.webhook and row is not None:
                if row.last_error:
                    code = str(row.last_error.get("code") or "WEBHOOK_CHECK_FAILED")
                    message = str(row.last_error.get("message") or "")
                    if s.error != {"code": code, "message": message[:500], "origin": WEBHOOK_CHECK}:
                        changes.update(failed(s, code, message, WEBHOOK_CHECK))
                elif s.error_origin == WEBHOOK_CHECK:
                    changes.update(cleared(s, WEBHOOK_CHECK))
            if published_ok is False:
                changes.update(
                    failed(s, EVENT_PUBLISH_FAILED, "An event could not be published", PUBLISH)
                )
            elif published_ok is True and s.error_origin == PUBLISH:
                changes.update(cleared(s, PUBLISH))
            return changes, None

        update_state(self.table, self.pk, state.source_ref, decide, state=state)
