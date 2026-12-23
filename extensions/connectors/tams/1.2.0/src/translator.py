"""The translator — one batch of the connector's hooks queue.

The ingress path is as built up to the queue: it verifies the connector's key and queues
the delivery's hint on the connector's FIFO hooks queue (one message group per
connector). In 1.0.0 the worker does not observe anything for a delivery: each
``tams.notification`` message, which is one delivery and one hint, becomes **one TAMS
event per watched source it concerns, published in the batch that received it** — no
time batching, no pending value, no store read and no assets call.

1. In poll mode the whole batch is acknowledged (``WebhookNotificationsSkipped{Reason=
   poll_mode}``); messages reach a polling worker only while a deactivation is in flight.
2. Each body is parsed against the message contract
   (``contracts/webhooks/connector-notification.schema.json``). An unparsable one, a hint
   with a field outside its five, or one naming another tenant or connector is logged by
   message id and acknowledged. A ``sweep`` an earlier worker queued is acknowledged: the
   tick sweeps in 1.0.0.
3. A hint maps to watched sources by ``flowId`` through each ``SOURCESTATE#``'s
   ``flow_ids`` and by ``sourceId`` through its ``renditions_scope_source_ids`` (and the
   watched Source itself), from one paged ``Query`` of the partition, and keeps **every**
   watched source that matches. None: ``TamsEventsUnmatched``; more than one:
   ``TamsEventsFannedOut``.
4. Per matched source, one conditional ``UpdateItem`` on its ``SOURCESTATE#`` row
   (:func:`decide`) and one event. Only a hint whose ``flowId`` is one of the source's
   ``playing_flow_ids`` moves ``head`` (``segments_added``: raised to the segment's end
   when later) or ``available_from`` (``segments_deleted``: raised to the deleted end,
   clamped to the head); the event carries the cumulative value and ``head_moved`` /
   ``available_from_moved``. The delivery that raised a value is kept beside it, so a
   redelivery publishes the same answer with the same ``deduplication_id``. Every other
   store event (the catalogue events) sets ``renditions_requested_at``.
5. Events are published in message order. A message whose event is refused (or any
   later message of the batch: one FIFO group) is answered as a batch item failure, so
   SQS delivers it again; nothing is dropped before it is published. The source records
   ``error {code: EVENT_PUBLISH_FAILED, origin: publish}``, and the next successful
   publish for it clears that origin only.
6. Then, at most once each and only for messages before any failure: the filter sync
   when a watched source's scope names a Source the store webhook's filters lack,
   ``pause`` or ``resume`` (the later wins), ``rotate``, ``check``.
7. Before each message or store step at least :data:`TIME_FLOOR_MS` must remain;
   otherwise every message not reached is made visible again at once and answered as a
   batch item failure.
8. ``WebhookLagSeconds`` per hint, and ``WEBHOOK#.last_delivery_at`` at most once a
   minute.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import tams_events as ev
from aws_lambda_powertools import Logger
from errors import WorkerError
from reconcile import EVENT_PUBLISH_FAILED, event_report_interval
from shared_utilities.tams import TamsTimeRange
from state import (
    PUBLISH,
    SourceState,
    WebhookRowChanged,
    cleared,
    failed,
    partition,
    save_webhook_row,
    update_state,
)
from webhook import iso, missing_filters, webhook_mode

logger = Logger(service="tams-connector", child=True)

#: Stop before a message or store step when less than this remains: one full-
#: configuration ``PUT`` with the client's own timeouts, with margin.
TIME_FLOOR_MS = 20_000
#: ``WEBHOOK#.last_delivery_at`` is written at most this often.
LAST_DELIVERY_EVERY_SECONDS = 60

NOTIFICATION = "tams.notification"
CONTROL_KINDS = ("check", "rotate", "pause", "resume")
#: ``sweep`` only arrives from an earlier worker's queue; it is acknowledged.
KINDS = (NOTIFICATION, "sweep", *CONTROL_KINDS)
#: ``WebhookNotifications{Kind}`` of each store event.
EVENT_KINDS = {
    "flows/segments_added": "segments_added",
    "flows/segments_deleted": "segments_deleted",
    "flows/created": "flow",
    "flows/updated": "flow",
    "flows/deleted": "flow",
    "sources/created": "source",
    "sources/updated": "source",
    "sources/deleted": "source",
}
_TAMS_ID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


@dataclass
class Message:
    message_id: str
    receipt: str
    kind: str
    body: dict[str, Any]


def parse(record: Mapping[str, Any]) -> Message | None:
    """One SQS record as a message of the contract, or ``None`` when it is not one."""
    try:
        body = json.loads(record.get("body") or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(body, dict) or body.get("v") != 1 or body.get("kind") not in KINDS:
        return None
    if body["kind"] == NOTIFICATION:
        hint = body.get("hint")
        if not isinstance(hint, dict) or hint.get("eventType") not in EVENT_KINDS:
            return None
        if set(hint) - set(ev.HINT_FIELDS):
            return None  # a hint is five fields; anything else is not one the ingress made
        ids = [hint.get("flowId"), hint.get("sourceId")]
        if not any(isinstance(i, str) and _TAMS_ID.fullmatch(i) for i in ids):
            return None
        if not all(isinstance(body.get(k), str) and body[k] for k in ("tenantId", "connectorId")):
            return None
        if not isinstance(body.get("deliveryId"), str) or not body["deliveryId"]:
            return None
    return Message(
        message_id=str(record.get("messageId") or ""),
        receipt=str(record.get("receiptHandle") or ""),
        kind=body["kind"],
        body=body,
    )


def _range_end(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        end = TamsTimeRange.parse(value).end
    except ValueError:
        return None
    return None if end is None else end.total_nanoseconds


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _seconds_between(earlier: str | None, later: datetime) -> float | None:
    moment = _parse_time(earlier)
    return None if moment is None else (later - moment).total_seconds()


@dataclass
class Delivery:
    """One hint and what it is published as."""

    message: Message
    hint: dict[str, Any]
    refs: list[str] = field(default_factory=list)


def decide(
    state: SourceState,
    hint: Mapping[str, Any],
    *,
    delivery_id: str,
    now: str,
    create_derived_asset_sources: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The ``UpdateItem`` one delivery makes on one watched source's row and the event's
    payload (``None`` when there is nothing to say yet: a segments hint before any head)."""
    event_type = hint["eventType"]
    flow_id = hint.get("flowId")
    playing = isinstance(flow_id, str) and flow_id.lower() in {
        f.lower() for f in state.playing_flow_ids
    }
    changes: dict[str, Any] = {"observed_at": now}
    if event_type == "flows/segments_added":
        end = _range_end(hint.get("timerange"))
        head = state.head
        moved = False
        if playing and end is not None:
            if head is None or end > head:
                head, moved = end, True
                changes.update(head=end, head_delivery=delivery_id, head_moved_at=now, end=None)
            elif end == head and state.head_delivery == delivery_id:
                moved = True  # a redelivery of the delivery that raised it
            stamp = _parse_time(hint.get("eventTimestamp"))
            stored = _parse_time(state.segments_updated)
            if stamp is not None and (stored is None or stamp > stored):
                changes["segments_updated"] = hint["eventTimestamp"]
        if head is None:
            return changes, None
        if create_derived_asset_sources and state.write_since is None and moved:
            changes["write_since"] = head
        if not create_derived_asset_sources and state.write_since is not None:
            changes["write_since"] = None
        updated = changes.get("segments_updated") or state.segments_updated
        return changes, {
            "flow_id": flow_id,
            "segment_timerange": hint.get("timerange") or None,
            "head": str(head),
            "head_moved": moved,
            "available_from": None if state.available_from is None else str(state.available_from),
            "segments_updated": updated,
        }
    if event_type == "flows/segments_deleted":
        end = _range_end(hint.get("timerange"))
        available = state.available_from
        moved = False
        previous = state.available_from_previous
        if playing and end is not None:
            target = min(end, state.head) if state.head is not None else end
            if available is None or target > available:
                previous, available, moved = available, target, True
                changes.update(
                    available_from=target,
                    available_from_previous=previous,
                    available_from_delivery=delivery_id,
                )
            elif target == available and state.available_from_delivery == delivery_id:
                moved = True
        if available is None:
            return changes, None
        payload: dict[str, Any] = {
            "flow_id": flow_id,
            "deleted_timerange": hint.get("timerange") or None,
            "available_from": str(available),
            "available_from_moved": moved,
        }
        if moved:
            payload["removed"] = {
                "start": str(previous if previous is not None else available),
                "end": str(available),
            }
        return changes, payload
    # A catalogue event: a flow or Source changed; every one asks for a refresh.
    changes["renditions_requested_at"] = now
    if event_type.startswith("flows/"):
        if not isinstance(flow_id, str):
            return changes, None
        return changes, {"flow_id": flow_id, "flow_source_id": hint.get("sourceId")}
    source_id = hint.get("sourceId")
    if not isinstance(source_id, str):
        return changes, None
    return changes, {
        "changed_source_id": source_id,
        "member": source_id.lower() != state.source_ref.lower(),
    }


class Batch:
    """One translator invocation; ``worker`` is the :class:`handler.Worker`."""

    def __init__(self, worker: Any, records: list[Mapping[str, Any]], context: Any) -> None:
        self.worker = worker
        self.records = records
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        self._remaining: Callable[[], int] = remaining if callable(remaining) else (lambda: 900_000)
        self.failures: list[Message] = []
        self.started = worker._now()
        self.events = ev.metrics_for(worker.metrics)

    def _time_left(self) -> bool:
        return self._remaining() >= TIME_FLOOR_MS

    def handle(self) -> dict[str, Any]:
        worker = self.worker
        hooks = worker.hooks
        is_webhook, row = hooks.mode()
        if not is_webhook:
            worker.metrics.notifications_skipped("poll_mode", len(self.records))
            return {"batchItemFailures": []}
        worker.mode = "webhook"
        messages: list[Message] = []
        for record in self.records:
            message = parse(record)
            if message is None:
                logger.warning(
                    "Unparsable hooks message acknowledged",
                    extra={"message_id": record.get("messageId")},
                )
                continue
            if message.kind == NOTIFICATION and (
                message.body.get("tenantId") != hooks.tenant_id
                or message.body.get("connectorId") != hooks.connector_id
            ):
                worker.metrics.webhook_notification("unmatched")
                self.events.unmatched()
                logger.warning(
                    "Hooks message for another connector acknowledged",
                    extra={"message_id": message.message_id},
                )
                continue
            messages.append(message)

        watched, states = partition(worker.table, worker.pk)
        by_flow: dict[str, list[str]] = {}
        by_source: dict[str, list[str]] = {}
        for ref in watched:
            by_source.setdefault(ref.lower(), []).append(ref)
            state = states.get(ref)
            if state is None:
                continue
            for flow_id in state.flow_ids:
                by_flow.setdefault(flow_id.lower(), []).append(ref)
            for source_id in state.renditions_scope_source_ids:
                refs = by_source.setdefault(source_id.lower(), [])
                if ref not in refs:
                    refs.append(ref)

        settings = worker.settings()
        report = event_report_interval(settings, webhook=True, row=row)
        controls: dict[str, Message] = {}
        delivered = False
        blocked = False
        for index, message in enumerate(messages):
            if blocked or not self._time_left():
                self._unreached(messages[index:])
                blocked = True
                break
            if message.kind == NOTIFICATION:
                delivered = True
                if not self._deliver(message, by_flow, by_source, states, settings, report):
                    self.failures.append(message)
                    # One FIFO group: nothing after a failed message may succeed.
                    self._unreached(messages[index + 1 :])
                    blocked = True
                    break
            elif message.kind == "sweep":
                worker.metrics.webhook_notification("sweep")
            else:
                if message.kind in ("check", "rotate"):
                    worker.metrics.webhook_notification(message.kind)
                if message.kind in ("pause", "resume"):
                    controls.pop("pause", None)
                    controls.pop("resume", None)
                controls[message.kind] = message

        steps: list[tuple[str, Message | None]] = []
        if not blocked:
            _watched, fresh = partition(worker.table, worker.pk)
            if any(missing_filters(row, fresh[ref]) for ref in _watched if ref in fresh):
                steps.append(("sync", None))
        for kind in ("pause", "resume", "rotate", "check"):
            if kind in controls:
                steps.append((kind, controls[kind]))
        for index, (kind, message) in enumerate(steps):
            if not self._time_left():
                self._unreached([m for _, m in steps[index:] if m is not None])
                break
            self._control(kind, message, settings)
        self._finish(delivered)
        return self._answer()

    def _deliver(
        self,
        message: Message,
        by_flow: dict[str, list[str]],
        by_source: dict[str, list[str]],
        states: dict[str, SourceState],
        settings: Any,
        report: int,
    ) -> bool:
        """Publish one delivery's events; ``False`` when one was refused."""
        worker = self.worker
        hint = dict(message.body["hint"])
        worker.metrics.webhook_notification(EVENT_KINDS[hint["eventType"]])
        self._lag(message)
        flow_id, source_id = hint.get("flowId"), hint.get("sourceId")
        refs: list[str] = []
        for ref in [
            *(by_flow.get(flow_id.lower(), []) if isinstance(flow_id, str) else []),
            *(by_source.get(source_id.lower(), []) if isinstance(source_id, str) else []),
        ]:
            if ref not in refs:
                refs.append(ref)
        if not refs:
            worker.metrics.webhook_notification("unmatched")
            self.events.unmatched()
            return True
        if len(refs) > 1:
            self.events.fanned_out()
        delivery_id = message.body["deliveryId"]
        now = iso(worker._now())
        detail_type = ev.STORE_EVENTS[hint["eventType"]]
        pendings: list[ev.Pending] = []
        for ref in refs:
            state = states.get(ref)
            if state is None or not state.asset_id or not state.store:
                self.events.unmatched()  # watched, not registered yet
                continue
            state, payload = update_state(
                worker.table,
                worker.pk,
                ref,
                lambda s, h=hint: decide(
                    s,
                    h,
                    delivery_id=delivery_id,
                    now=now,
                    create_derived_asset_sources=settings.create_derived_asset_sources,
                ),
            )
            states[ref] = state
            if payload is None:
                continue
            if detail_type == ev.STORE_EVENTS["flows/segments_added"]:
                payload["report_interval"] = report
            pending = ev.build(
                detail_type,
                ev.Envelope(
                    tenant_id=worker.hooks.tenant_id,
                    connector_id=worker.hooks.connector_id,
                    asset_id=state.asset_id,
                    source_ref=ref,
                    store=state.store,
                    mode="webhook",
                ),
                tams_event_type=hint["eventType"],
                observed_by=ev.DELIVERY,
                observed_at=worker._now(),
                deduplication_id=ev.delivery_key(delivery_id, state.asset_id, detail_type),
                delivery_id=delivery_id,
                received_at=message.body.get("receivedAt"),
                provider_payload=ev.hint_payload(hint),
                payload=payload,
            )
            pendings.append(pending)
        ok = ev.publish(pendings, metrics=self.events, **self._publisher())
        for pending in pendings:
            self._record_publish(pending.source_ref, states, ok=pending.published)
        return ok

    def _publisher(self) -> dict[str, Any]:
        publisher = getattr(self.worker, "publisher", None)
        return {} if publisher is None else {"publisher": publisher}

    def _record_publish(self, ref: str, states: dict[str, SourceState], *, ok: bool) -> None:
        worker = self.worker

        def decide_error(s: SourceState) -> tuple[dict[str, Any], None]:
            if ok:
                return (cleared(s, PUBLISH) if s.error_origin == PUBLISH else {}), None
            return failed(s, EVENT_PUBLISH_FAILED, "An event could not be published", PUBLISH), None

        try:
            states[ref], _ = update_state(
                worker.table, worker.pk, ref, decide_error, state=states.get(ref)
            )
        except Exception as exc:  # noqa: BLE001 — bookkeeping never fails the batch
            logger.warning(
                "Publish outcome not recorded",
                extra={"source_ref": ref, "error": type(exc).__name__},
            )

    def _control(self, kind: str, message: Message | None, settings: Any) -> None:
        worker = self.worker
        hooks = worker.hooks
        is_webhook, _row = hooks.mode()
        if not is_webhook:
            return  # deactivating since the batch started: nothing may touch the webhook
        watched, states = partition(worker.table, worker.pk)
        watched_states = [s for ref, s in states.items() if ref in watched]
        client = worker.webhook_client(settings)
        try:
            if kind == "check":
                hooks.check(
                    client=client,
                    states=watched_states,
                    reconcile_minutes=settings.reconcile_interval_minutes,
                )
            elif kind == "sync":
                hooks.sync(client=client, states=watched_states)
            elif kind == "rotate":
                hooks.rotate(reconcile_minutes=settings.reconcile_interval_minutes)
            elif kind == "pause":
                hooks.pause(client=client, states=watched_states)
            elif kind == "resume":
                hooks.resume(client=client, states=watched_states)
        except Exception as exc:  # noqa: BLE001 — delivered again by SQS, not lost
            code = exc.code if isinstance(exc, WorkerError) else type(exc).__name__
            logger.warning("Hooks control step failed", extra={"kind": kind, "error": code})
            if message is not None:
                self.failures.append(message)

    def _lag(self, message: Message) -> None:
        hint = message.body.get("hint") or {}
        event_at = _parse_time(hint.get("eventTimestamp"))
        received_at = _parse_time(message.body.get("receivedAt"))
        if event_at is None or received_at is None:
            return
        try:
            self.worker.metrics.webhook_lag((received_at - event_at).total_seconds())
        except (TypeError, ValueError):
            return

    def _finish(self, delivered: bool) -> None:
        if not delivered:
            return
        hooks = self.worker.hooks
        row = hooks.row()
        if row is None or not webhook_mode(hooks.env, row):
            return
        since = _seconds_between(row.last_delivery_at, self.started)
        if since is not None and since < LAST_DELIVERY_EVERY_SECONDS:
            return
        try:
            save_webhook_row(
                self.worker.table,
                self.worker.pk,
                row.with_(last_delivery_at=iso(self.started)),
                expected_state=row.state,
            )
        except WebhookRowChanged:
            return

    def _unreached(self, messages: list[Message]) -> None:
        """Make each message visible again at once and answer it as a failure."""
        queue_url = self.worker.hooks.env.queue_url
        for message in messages:
            if message in self.failures:
                continue
            self.failures.append(message)
            try:
                self.worker.hooks._sqs().change_message_visibility(
                    QueueUrl=queue_url, ReceiptHandle=message.receipt, VisibilityTimeout=0
                )
            except Exception as exc:  # noqa: BLE001 — redelivered after the timeout instead
                logger.warning(
                    "Visibility not reset",
                    extra={"message_id": message.message_id, "error": type(exc).__name__},
                )
        if messages:
            logger.info("Batch stopped before the end", extra={"unreached": len(messages)})

    def _answer(self) -> dict[str, Any]:
        return {"batchItemFailures": [{"itemIdentifier": m.message_id} for m in self.failures]}


def is_sqs_event(event: Any) -> bool:
    records = event.get("Records") if isinstance(event, dict) else None
    return (
        isinstance(records, list)
        and bool(records)
        and all(isinstance(r, dict) and r.get("eventSource") == "aws:sqs" for r in records)
    )


def handle(worker: Any, event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    """The SQS batch; answers ``{"batchItemFailures": [...]}``."""
    records = list(event.get("Records") or ())
    try:
        return Batch(worker, records, context).handle()
    except Exception as exc:  # noqa: BLE001 — the whole batch is delivered again
        code = exc.code if isinstance(exc, WorkerError) else type(exc).__name__
        logger.error("Hooks batch failed", extra={"error": code})
        return {
            "batchItemFailures": [
                {"itemIdentifier": str(r.get("messageId") or "")} for r in records
            ]
        }
