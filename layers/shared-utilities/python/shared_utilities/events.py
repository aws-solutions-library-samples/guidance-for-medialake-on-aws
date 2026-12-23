"""Domain event publishing for Media Lake Lambda functions.

Provides a fire-and-forget ``publish_event()`` helper that accepts
domain event dataclasses (with ``source`` and ``detail_type`` fields)
and publishes them to EventBridge. ``publish_detail()`` is the dict-shaped
twin for payloads assembled inline (task lifecycle routes, workers re-emitting
upstream facts): same envelope, same rejected-entry check, so no domain needs
its own ``put_events`` wrapper. ``publish_ordered_events()`` is the only path
for events a FIFO subscriber orders per group: it sends their ``event_group_id``
and ``deduplication_id`` as the EventsV2 ``SystemMetadata`` and keeps them in
``detail``.

Usage::

    from shared_utilities.events import publish_event
    from domain.events import AssetCreated

    publish_event(
        AssetCreated(
            asset_id="a-123",
            tenant_id="t-456",
        )
    )

The function reads ``EVENT_BUS_NAME`` from the environment and uses
the request context for correlation metadata. Failures — a transport error OR
an entry EventBridge rejected (``FailedEntryCount > 0`` on an HTTP 200) — are
logged at ERROR, counted on the ``MediaLake/Events PublishFailed`` metric and
reported as ``None``, but never raised: event publishing must not break the
request path.

**Transport.** When ``EVENT_BUS_ARN`` names an EventsV2 bus (``LambdaFactory``
injects it wherever the Region offers EventsV2), every publish goes there through
the ``eventbridgev2`` client, with an ``EventGroupId`` (the aggregate the event is
about) and a ``DeduplicationId`` (:mod:`shared_utilities.event_groups`). The V2 →
classic bridge carries each event on to the classic bus, so classic rules keep
working. Without ``EVENT_BUS_ARN`` the classic ``EVENT_BUS_NAME`` transport is used,
unchanged. A ``DEDUPLICATED`` result is a success (the bus already holds the event)
and is counted on ``PublishDeduplicated`` rather than ``PublishFailed``.

A caller that names a *different* bus (``event_bus_name=`` other than the app bus,
e.g. the satellite redrive's primary-bus ARN) or injects its own ``client`` keeps
the classic transport: both mean "this exact classic bus", not "the app bus".

"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import UTC, datetime
from typing import Any

import boto3

from shared_utilities.activity import attach_activity
from shared_utilities.event_groups import (
    NOT_DECLARED,
    deduplication_id,
    group_key,
    resolve_event_group,
)
from shared_utilities.request_context import get_request_context

logger = logging.getLogger(__name__)

_events_client: Any = None
_events_v2_client: Any = None

#: Env var naming the EventsV2 bus ARN; its presence selects the V2 transport.
EVENT_BUS_ARN_ENV = "EVENT_BUS_ARN"

#: EventsV2 ``PutEvents`` takes up to 100 entries; classic takes 10.
V2_MAX_ENTRIES = 100
CLASSIC_MAX_ENTRIES = 10

#: Budget for the summed entry sizes of one PutEvents request. Classic PutEvents
#: rejects a request whose entries total 1 MB or more; the EventsV2 limit is taken
#: to be the same. A chunk is closed before it would exceed this, so a few large
#: events cannot make a whole batch fail together. Kept under the limit for the
#: per-entry overhead the size calculation adds.
MAX_REQUEST_BYTES = 900 * 1024


def _entry_size(item: _Outgoing) -> int:
    """PutEvents entry size as EventBridge counts it (UTF-8 source, type, detail)."""
    return (
        len(item.source.encode()) + len(item.detail_type.encode()) + len(item.detail_json.encode())
    )


def _chunks(items: list[_Outgoing], max_entries: int) -> list[list[_Outgoing]]:
    """Split ``items`` by entry count and summed size, preserving order."""
    out: list[list[_Outgoing]] = []
    chunk: list[_Outgoing] = []
    size = 0
    for item in items:
        n = _entry_size(item)
        if chunk and (len(chunk) >= max_entries or size + n > MAX_REQUEST_BYTES):
            out.append(chunk)
            chunk, size = [], 0
        chunk.append(item)
        size += n
    if chunk:
        out.append(chunk)
    return out


def _get_client() -> Any:
    """Lazy-initialise the classic EventBridge client."""
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


def _get_v2_client() -> Any:
    """Lazy-initialise the EventsV2 (``eventbridgev2``) client. Needs botocore >= 1.44."""
    global _events_v2_client
    if _events_v2_client is None:
        _events_v2_client = boto3.client("eventbridgev2")
    return _events_v2_client


def v2_bus_arn() -> str | None:
    """The EventsV2 bus ARN from ``EVENT_BUS_ARN``, or ``None`` (classic transport)."""
    arn = os.environ.get(EVENT_BUS_ARN_ENV, "")
    return arn if ":event-busv2/" in arn else None


def _v2_target(event_bus_name: str | None, client: Any) -> str | None:
    """The V2 bus to publish to, or ``None`` for classic (see the module docstring)."""
    if client is not None:
        return None
    if event_bus_name and ":event-busv2/" in event_bus_name:
        return event_bus_name
    arn = v2_bus_arn()
    if arn is None:
        return None
    app_bus = os.environ.get("EVENT_BUS_NAME", "")
    if event_bus_name and event_bus_name != app_bus:
        return None
    return arn


#: EMF namespace/metric for rejected or failed PutEvents entries. Raw EMF
#: rather than the Powertools ``Metrics`` object for the same reasons as
#: ``health_gauge``: no namespace env var to forget, no flush to miss.
EVENT_PUBLISH_FAILED_NAMESPACE = "MediaLake/Events"
EVENT_PUBLISH_FAILED_METRIC = "PublishFailed"
#: A V2 publish the bus suppressed as a duplicate (success, but not a new event).
EVENT_PUBLISH_DEDUPLICATED_METRIC = "PublishDeduplicated"


def _emit_publish_failed(source: str, detail_type: str) -> None:
    """Count one failed publish as a CloudWatch metric via an EMF log line."""
    _emit_count(EVENT_PUBLISH_FAILED_METRIC, source, detail_type)


def _emit_count(metric_name: str, source: str, detail_type: str) -> None:
    """Count one publish outcome as an EMF metric (undimensioned + by source/type)."""
    try:
        document = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": EVENT_PUBLISH_FAILED_NAMESPACE,
                        # Two series: the undimensioned one is what the platform
                        # alarm watches (an alarm needs one exact dimension set,
                        # and "any producer" has none); the dimensioned one is
                        # for finding WHICH producer afterwards.
                        "Dimensions": [[], ["Source", "DetailType"]],
                        "Metrics": [{"Name": metric_name, "Unit": "Count"}],
                    }
                ],
            },
            "Source": source,
            "DetailType": detail_type,
            metric_name: 1,
        }
        sys.stdout.write(json.dumps(document, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except Exception:  # pragma: no cover - metrics must never break publishing
        logger.debug("Could not emit %s metric", metric_name, exc_info=True)


def _put_entry(entry: dict[str, Any], *, event_id: str, client: Any = None) -> bool:
    """Put ONE entry and report whether EventBridge accepted it.

    ``PutEvents`` returns HTTP 200 even when an entry is rejected; the rejection
    is only visible in ``FailedEntryCount`` and ``Entries[i].ErrorCode``.
    Both a transport exception and a rejected entry are logged at ERROR with the
    routing fields and ``ErrorCode`` (never the payload), counted on the
    ``PublishFailed`` metric, and reported as ``False`` so the caller returns
    ``None`` instead of an event id nothing will ever receive. Publishing stays
    fire-and-forget: this never raises into the request path.
    """
    source = str(entry.get("Source", ""))
    detail_type = str(entry.get("DetailType", ""))
    try:
        response = (client or _get_client()).put_events(Entries=[entry])
    except Exception as exc:
        logger.error(
            "EventBridge put_events failed",
            extra={
                "event_id": event_id,
                "source": source,
                "detail_type": detail_type,
                "event_bus_name": entry.get("EventBusName"),
                "error": repr(exc),
            },
        )
        _emit_publish_failed(source, detail_type)
        return False

    # Only a real response dict carries a verdict; a stubbed client that returns
    # something else is treated as accepted (``MagicMock.__int__`` is 1).
    if isinstance(response, dict) and int(response.get("FailedEntryCount") or 0) > 0:
        failed = next(iter(response.get("Entries") or []), {}) or {}
        logger.error(
            "EventBridge rejected event entry",
            extra={
                "event_id": event_id,
                "source": source,
                "detail_type": detail_type,
                "event_bus_name": entry.get("EventBusName"),
                "error_code": failed.get("ErrorCode"),
                "error_message": failed.get("ErrorMessage"),
            },
        )
        _emit_publish_failed(source, detail_type)
        return False
    return True


@dataclass(frozen=True)
class _Outgoing:
    """One event ready to publish, independent of transport."""

    source: str
    detail_type: str
    detail_json: str
    event_id: str
    group_id: str
    #: The EventsV2 ``DeduplicationId``; empty derives it from source, type and id.
    dedup_id: str = ""


def _outgoing(
    source: str,
    detail_type: str,
    detail: Mapping[str, Any],
    *,
    event_id: str,
    group_by: Any = NOT_DECLARED,
) -> _Outgoing:
    return _Outgoing(
        source=source,
        detail_type=detail_type,
        detail_json=json.dumps(detail, default=str),
        event_id=event_id,
        group_id=resolve_event_group(source, detail, event_id=event_id, group_by=group_by),
    )


def _log_rejected(item: _Outgoing, bus: str, error_code: Any, error_message: Any) -> None:
    logger.error(
        "EventBridge rejected event entry",
        extra={
            "event_id": item.event_id,
            "source": item.source,
            "detail_type": item.detail_type,
            "event_bus_name": bus,
            "error_code": error_code,
            "error_message": error_message,
        },
    )
    _emit_publish_failed(item.source, item.detail_type)


def _put_v2(items: list[_Outgoing], bus_arn: str) -> list[bool] | None:
    """Publish to EventsV2 in chunks of 100. ``None`` means "no V2 client here".

    Per entry: an ``ErrorCode`` is a rejection (logged, ``PublishFailed``);
    ``SuccessCode: DEDUPLICATED`` is a success the bus already held
    (``PublishDeduplicated``); anything else accepted. A transport exception fails
    every entry in its chunk.
    """
    try:
        client = _get_v2_client()
    except Exception as exc:  # UnknownServiceError: botocore < 1.44 on the path
        logger.error(
            "EventsV2 client unavailable; publishing to the classic bus instead",
            extra={"error": repr(exc), "event_bus_arn": bus_arn},
        )
        for item in items:
            _emit_count("PublishTransportFallback", item.source, item.detail_type)
        return None

    results: list[bool] = []
    for chunk in _chunks(items, V2_MAX_ENTRIES):
        entries = [
            {
                "Source": item.source,
                "DetailType": item.detail_type,
                "Detail": item.detail_json,
                "SystemMetadata": {
                    "EventGroupId": item.group_id,
                    "DeduplicationId": item.dedup_id
                    or deduplication_id(item.source, item.detail_type, item.event_id),
                },
            }
            for item in chunk
        ]
        try:
            response = client.put_events(EventBusArn=bus_arn, Entries=entries)
        except Exception as exc:
            for item in chunk:
                logger.error(
                    "EventsV2 put_events failed",
                    extra={
                        "event_id": item.event_id,
                        "source": item.source,
                        "detail_type": item.detail_type,
                        "event_bus_arn": bus_arn,
                        "error": repr(exc),
                    },
                )
                _emit_publish_failed(item.source, item.detail_type)
            results.extend([False] * len(chunk))
            continue
        verdicts = response.get("Entries") if isinstance(response, dict) else None
        if not isinstance(verdicts, list):
            # A stubbed client with no verdict reads as accepted, as on classic.
            results.extend([True] * len(chunk))
            continue
        for index, item in enumerate(chunk):
            verdict = verdicts[index] if index < len(verdicts) else {}
            if verdict.get("ErrorCode"):
                _log_rejected(item, bus_arn, verdict.get("ErrorCode"), verdict.get("ErrorMessage"))
                results.append(False)
                continue
            if verdict.get("SuccessCode") == "DEDUPLICATED":
                _emit_count(EVENT_PUBLISH_DEDUPLICATED_METRIC, item.source, item.detail_type)
            results.append(True)
    return results


def _put_classic(items: list[_Outgoing], bus: str, client: Any) -> list[bool]:
    """Publish to a classic bus: one entry per call for one event, 10 per call for many."""
    if len(items) == 1:
        item = items[0]
        entry = {
            "Source": item.source,
            "DetailType": item.detail_type,
            "Detail": item.detail_json,
            "EventBusName": bus,
        }
        return [_put_entry(entry, event_id=item.event_id, client=client)]
    results: list[bool] = []
    for chunk in _chunks(items, CLASSIC_MAX_ENTRIES):
        entries = [
            {
                "Source": item.source,
                "DetailType": item.detail_type,
                "Detail": item.detail_json,
                "EventBusName": bus,
            }
            for item in chunk
        ]
        try:
            response = (client or _get_client()).put_events(Entries=entries)
        except Exception as exc:
            for item in chunk:
                logger.error(
                    "EventBridge put_events failed",
                    extra={
                        "event_id": item.event_id,
                        "source": item.source,
                        "detail_type": item.detail_type,
                        "event_bus_name": bus,
                        "error": repr(exc),
                    },
                )
                _emit_publish_failed(item.source, item.detail_type)
            results.extend([False] * len(chunk))
            continue
        verdicts = response.get("Entries") if isinstance(response, dict) else None
        if not isinstance(verdicts, list):
            results.extend([True] * len(chunk))
            continue
        for index, item in enumerate(chunk):
            verdict = verdicts[index] if index < len(verdicts) else {}
            if verdict.get("ErrorCode"):
                _log_rejected(item, bus, verdict.get("ErrorCode"), verdict.get("ErrorMessage"))
                results.append(False)
            else:
                results.append(True)
    return results


def _send(
    items: list[_Outgoing], *, event_bus_name: str | None = None, client: Any = None
) -> list[bool]:
    """Publish ``items`` on the selected transport; one acceptance verdict per item.

    Returns all-``False`` when no bus is configured at all (publishing is then
    suppressed, as it always was without ``EVENT_BUS_NAME``).
    """
    if not items:
        return []
    v2 = _v2_target(event_bus_name, client)
    if v2 is not None:
        verdicts = _put_v2(items, v2)
        if verdicts is not None:
            return verdicts
    bus = event_bus_name or os.environ.get("EVENT_BUS_NAME", "")
    if not bus:
        return [False] * len(items)
    return _put_classic(items, bus, client)


def _bus_configured(event_bus_name: str | None) -> bool:
    return bool(event_bus_name or os.environ.get("EVENT_BUS_NAME") or v2_bus_arn())


def _resolve_performed_by(ctx: Any) -> str | None:
    """Resolve the ``performed_by`` attribution for an event envelope.

    - Service principal (``ctx.principal_type == "service"``) →
      ``"service:{principal_id}"`` so machine actions are attributable and
      distinguishable from a human ``user_id``.
    - API-key principal (``ctx.principal_type == "api_key"``) →
      ``"api_key:{principal_id}"`` (the key id), mirroring the service branch —
      an API key has no ``user_id`` so it would otherwise attribute to nothing.
    - User (default) → ``ctx.user_id`` (unchanged behaviour).
    - No recognised principal → ``None`` (no ``performed_by`` key, as before).

    Uses ``getattr`` defaults so an older ``RequestContext`` without the
    principal fields still resolves to the user path.
    """
    principal_type = getattr(ctx, "principal_type", "user")
    if principal_type in ("service", "api_key"):
        principal_id = getattr(ctx, "principal_id", "") or ctx.user_id
        if principal_id:
            return f"{principal_type}:{principal_id}"
        return None
    return ctx.user_id or None


def publish_event(event: Any, *, event_bus_name: str | None = None) -> str | None:
    """Publish a domain event dataclass to EventBridge.

    The *event* must be a ``@dataclass`` with at least ``source`` and
    ``detail_type`` attributes.  All other fields are serialised into
    the EventBridge ``Detail`` JSON payload together with envelope
    metadata (``event_id``, ``tenant_id``, ``correlation_id``, etc.).

    Args:
        event: A domain event dataclass instance.
        event_bus_name: Override for the bus name.  Falls back to the
            ``EVENT_BUS_NAME`` environment variable.

    Returns:
        The generated event ID on success, or ``None`` if publishing
        was suppressed (missing bus name) or failed.
    """
    item = _outgoing_from_event(event, event_bus_name=event_bus_name)
    if item is None:
        return None
    return item.event_id if _send([item], event_bus_name=event_bus_name)[0] else None


def _outgoing_from_event(event: Any, *, event_bus_name: str | None) -> _Outgoing | None:
    """Envelope a domain event dataclass; ``None`` when no bus is configured."""
    if not _bus_configured(event_bus_name):
        return None

    # Build detail from dataclass fields
    detail = asdict(event)

    # Remove routing fields — they go into the Entry, not Detail
    detail.pop("source", None)
    detail.pop("detail_type", None)
    # A field the contract allows to be absent but not null: ``event_omit_when_none`` on the
    # dataclass names it, and it leaves the detail while it holds ``None``.
    for name in getattr(type(event), "event_omit_when_none", ()):
        if detail.get(name, "") is None:
            del detail[name]

    event_id = _stamp_envelope(detail, overwrite=True)
    attach_activity(event, detail)
    return _outgoing(
        event.source,
        event.detail_type,
        detail,
        event_id=event_id,
        group_by=getattr(type(event), "event_group_by", NOT_DECLARED),
    )


def outbox_entry(event: Any, *, event_id: str, tenant_id: str) -> dict[str, Any]:
    """A domain event prepared for a transactional outbox, not published.

    Same envelope as :func:`publish_event`, but the caller fixes ``event_id`` (the
    committed operation's id, so a relayed duplicate carries the same id) and the
    tenant. The request context's correlation id and attribution are captured now,
    while the request is still in scope, because the relay that publishes the
    entry runs later without it.

    Returns ``{"source", "detail_type", "detail"}`` where ``detail`` is the JSON
    string to send. Pass the stored value to :func:`put_outbox_entries`.
    """
    detail = asdict(event)
    detail.pop("source", None)
    detail.pop("detail_type", None)
    _stamp_envelope(detail, overwrite=True, tenant_id=tenant_id)
    detail["event_id"] = event_id
    attach_activity(event, detail)
    return {
        "source": str(event.source),
        "detail_type": str(event.detail_type),
        "detail": json.dumps(detail, default=str, separators=(",", ":")),
    }


def put_outbox_entries(
    entries: list[dict[str, Any]], *, event_bus_name: str | None = None, client: Any = None
) -> list[bool]:
    """Publish stored :func:`outbox_entry` values; one accepted/rejected flag per entry.

    Uses the same transport as :func:`publish_events`: the EventsV2 bus where one is
    configured, with the entry's own ``event_id`` behind the ``DeduplicationId`` (so a
    relay that sends an entry twice gets ``DEDUPLICATED``, a success), else the classic
    bus. Requests are split by entry count and summed size, and every response entry is
    checked, so one rejected event never hides behind an HTTP 200. Raises when no bus is
    configured: unlike request-path publishing, a relay with nowhere to publish must
    fail loudly and retry rather than drop.
    """
    if not _bus_configured(event_bus_name):
        raise RuntimeError("EVENT_BUS_NAME is not set; the outbox cannot be relayed")
    results: list[bool] = [False] * len(entries)
    items: list[_Outgoing] = []
    positions: list[int] = []
    for index, entry in enumerate(entries):
        item = _outbox_item(entry)
        if item is None:
            # Never sent under a made-up id: that would defeat the DeduplicationId the
            # outbox exists to provide, and publish a detail no consumer can read. The
            # entry stays pending, and its age alarm reports it.
            logger.error(
                "Outbox entry has no readable detail or event id; not published",
                extra={"source": entry.get("source"), "detail_type": entry.get("detail_type")},
            )
            _emit_publish_failed(
                str(entry.get("source") or ""), str(entry.get("detail_type") or "")
            )
            continue
        items.append(item)
        positions.append(index)
    verdicts = _send(items, event_bus_name=event_bus_name, client=client)
    for index, ok in zip(positions, verdicts, strict=True):
        results[index] = ok
    return results


def _outbox_item(entry: Mapping[str, Any]) -> _Outgoing | None:
    """One stored :func:`outbox_entry` as an :class:`_Outgoing`, or ``None`` if unusable.

    Unusable means a detail that is not a JSON object, or one without the ``event_id``
    :func:`outbox_entry` always stamps.
    """
    detail_json = entry.get("detail")
    try:
        detail = json.loads(detail_json) if isinstance(detail_json, str) else None
    except ValueError:
        detail = None
    if not isinstance(detail, dict) or not detail.get("event_id"):
        return None
    source = str(entry.get("source") or "")
    detail_type = str(entry.get("detail_type") or "")
    if not source or not detail_type:
        return None
    event_id = str(detail["event_id"])
    return _Outgoing(
        source=source,
        detail_type=detail_type,
        detail_json=detail_json,
        event_id=event_id,
        group_id=resolve_event_group(source, detail, event_id=event_id),
    )


def _stamp_envelope(
    detail: dict[str, Any],
    *,
    overwrite: bool,
    tenant_id: str | None = None,
) -> str:
    """Add the platform envelope to *detail* in place and return its event id.

    Envelope fields: ``event_id``, ``timestamp``, ``tenant_id``,
    ``correlation_id`` and ``performed_by`` (the last three only when the
    request context carries them). With ``overwrite=True`` (typed dataclass
    events) a fresh ``event_id``/``timestamp`` and the context's
    ``correlation_id``/``performed_by`` always win; with ``overwrite=False``
    (dict payloads assembled by the caller) an existing value is kept, so a
    worker that forwards an upstream ``correlation_id`` or replays a stored
    event does not have its envelope rewritten.

    ``tenant_id`` is the caller-authenticated tenant: when given it is
    stamped unconditionally, so no inline payload can omit or spoof it.
    """
    ctx = get_request_context()
    if overwrite or not detail.get("event_id"):
        detail["event_id"] = str(uuid.uuid4())
    if overwrite or not detail.get("timestamp"):
        detail["timestamp"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    if tenant_id is not None:
        detail["tenant_id"] = tenant_id
    elif ctx.tenant_id and "tenant_id" not in detail:
        detail["tenant_id"] = ctx.tenant_id
    if ctx.correlation_id and (overwrite or not detail.get("correlation_id")):
        detail["correlation_id"] = ctx.correlation_id
    # Attribution: machine actions are first-class. A service principal is
    # attributed as ``service:{principal_id}`` (distinguishable from a human
    # user_id); a user keeps the existing ``user_id`` value unchanged.
    performed_by = _resolve_performed_by(ctx)
    if performed_by and (overwrite or not detail.get("performed_by")):
        detail["performed_by"] = performed_by
    return str(detail["event_id"])


def publish_detail(
    source: str,
    detail_type: str,
    detail: Mapping[str, Any],
    *,
    tenant_id: str | None = None,
    event_bus_name: str | None = None,
    client: Any = None,
    group_by: str | None = NOT_DECLARED,
    activity: Mapping[str, Any] | None = None,
) -> str | None:
    """Publish a dict-shaped event with the same envelope as :func:`publish_event`.

    For call sites whose payload is assembled inline rather than as a domain
    dataclass (task lifecycle routes, workers re-emitting upstream facts).
    The platform envelope is added on top of *detail* — never replacing a
    value the caller set — and the entry goes through the same
    ``FailedEntryCount`` check as every other publish, so a rejected entry
    is logged, counted and reported as ``None`` instead of vanishing.

    Args:
        source: EventBridge ``Source`` (``media-lake.<domain>``).
        detail_type: EventBridge ``DetailType``.
        detail: Business payload. Not mutated.
        tenant_id: Caller-authenticated tenant to stamp unconditionally.
            Omit to inherit the request context's tenant when absent.
        event_bus_name: Override for the bus name (name or ARN). Falls back
            to ``EVENT_BUS_NAME``.
        client: EventBridge client to use instead of the module's lazily
            created one — for workers that take an injected client. An injected
            client always means the classic transport.
        group_by: EventsV2 event group field, as ``event_group_by`` on a dataclass
            (a field name, or ``None`` for a group of one). Omit to use the
            source's default aggregate (:mod:`shared_utilities.event_groups`).
        activity: The semantic activity block for user-visible events, built
            with :func:`shared_utilities.activity.activity_block`. Kept when
            the caller already put one in *detail*.

    Returns:
        The event id on success, ``None`` if suppressed (no bus) or rejected.
    """
    if not _bus_configured(event_bus_name):
        return None

    payload = dict(detail)
    event_id = _stamp_envelope(payload, overwrite=False, tenant_id=tenant_id)
    if activity and not payload.get("activity"):
        payload["activity"] = dict(activity)
    item = _outgoing(source, detail_type, payload, event_id=event_id, group_by=group_by)
    ok = _send([item], event_bus_name=event_bus_name, client=client)[0]
    return event_id if ok else None


def publish_raw_detail(
    source: str,
    detail_type: str,
    detail: Mapping[str, Any],
    *,
    event_id: str | None = None,
    group_by: str | None = NOT_DECLARED,
    event_bus_name: str | None = None,
) -> bool:
    """Publish ``detail`` exactly as given — no envelope fields are added.

    For producers whose detail shape is pinned by a contract that does not carry the
    platform envelope (``TriggerRejected``, name-history relays, deploy-time seeding).
    Same transport selection, failure check and metrics as :func:`publish_detail`.
    ``event_id`` only feeds the EventsV2 dedup key and the default group; a fresh one
    is minted when omitted, so two calls are never deduplicated against each other.

    Returns ``True`` when the bus accepted (or deduplicated) the entry.
    """
    if not _bus_configured(event_bus_name):
        return False
    item = _outgoing(
        source,
        detail_type,
        detail,
        event_id=event_id or str(uuid.uuid4()),
        group_by=group_by,
    )
    return _send([item], event_bus_name=event_bus_name)[0]


class PublishRejectedError(RuntimeError):
    """Raised by :func:`put_entries_or_raise` when any entry was not accepted."""


def put_entries_or_raise(entries: list[dict[str, Any]], *, client: Any = None) -> int:
    """Publish classic-shaped entries and **raise** if any is not accepted.

    For callers whose correctness depends on the publish — a stream relay that
    must retry its batch, a seeding custom resource that must not record success.
    Each entry is the classic ``{Source, DetailType, Detail, EventBusName}``. On
    EventsV2 (``EVENT_BUS_ARN`` set, entries naming the app bus, no injected client)
    they go to the V2 bus with an event group and dedup key derived from their
    ``Detail``; otherwise to classic in chunks of 10. Returns the number accepted.
    """
    if not entries:
        return 0
    bus_names = {str(e.get("EventBusName") or "") for e in entries}
    single_bus = next(iter(bus_names)) if len(bus_names) == 1 else None
    items = []
    for entry in entries:
        detail = json.loads(entry.get("Detail") or "{}")
        event_id = str(detail.get("event_id") or uuid.uuid4())
        items.append(
            _outgoing(str(entry["Source"]), str(entry["DetailType"]), detail, event_id=event_id)
        )
    if single_bus is None:
        verdicts = [
            _send([item], event_bus_name=str(entry.get("EventBusName") or ""), client=client)[0]
            for item, entry in zip(items, entries, strict=True)
        ]
    else:
        verdicts = _send(items, event_bus_name=single_bus or None, client=client)
    failed = [item for item, ok in zip(items, verdicts, strict=True) if not ok]
    if failed:
        raise PublishRejectedError(
            f"PutEvents rejected {len(failed)} of {len(items)} entries: "
            + ", ".join(sorted({f"{i.source}/{i.detail_type}" for i in failed}))
        )
    return len(items)


def publish_events(
    events: list[Any],
    *,
    event_bus_name: str | None = None,
) -> list[str | None]:
    """Publish multiple domain event dataclasses in as few calls as the bus allows.

    One ``PutEvents`` per 100 entries on EventsV2 (10 on classic) instead of one per
    event. Each entry is still accepted or rejected on its own.

    Args:
        events: List of domain event dataclass instances.
        event_bus_name: Override for the bus name.

    Returns:
        List of event IDs (None for any that failed).
    """
    items: list[_Outgoing | None] = []
    for event in events:
        try:
            items.append(_outgoing_from_event(event, event_bus_name=event_bus_name))
        except Exception:
            logger.warning("Failed to envelope event: %s", event, exc_info=True)
            items.append(None)
    ready = [item for item in items if item is not None]
    verdicts = iter(_send(ready, event_bus_name=event_bus_name) if ready else [])
    return [
        (item.event_id if next(verdicts) else None) if item is not None else None for item in items
    ]


#: ``event_group_id``: the ordering key (EventsV2 ``SystemMetadata.EventGroupId``).
EVENT_GROUP_ID_PATTERN = re.compile(r"^[A-Za-z0-9_:.-]{1,128}$")
#: ``deduplication_id``: the deduplication key (EventsV2 ``SystemMetadata.DeduplicationId``).
MAX_DEDUPLICATION_ID_LENGTH = 128


class OrderedEventError(ValueError):
    """An ordered event without valid ordering and deduplication keys."""


@dataclass
class OrderedEnvelope:
    """Base for an event published in order per group (``publish_ordered_events``).

    The two keys are filled by :func:`publish_ordered_events` and nothing else. A
    subclass declares its own payload fields with defaults.
    """

    event_group_id: str = ""
    deduplication_id: str = ""


@dataclass(frozen=True)
class OrderedEvent:
    """One entry of :func:`publish_ordered_events`: the event and its two keys."""

    event: OrderedEnvelope
    event_group_id: str
    deduplication_id: str


def _check_ordered(entry: OrderedEvent) -> None:
    if not isinstance(entry, OrderedEvent) or not isinstance(entry.event, OrderedEnvelope):
        raise OrderedEventError(
            "an ordered entry is an OrderedEvent around an OrderedEnvelope event"
        )
    if not is_dataclass(entry.event):
        raise OrderedEventError("an ordered event must be a dataclass")
    group = entry.event_group_id
    if not isinstance(group, str) or not EVENT_GROUP_ID_PATTERN.match(group):
        raise OrderedEventError(
            "event_group_id must be 1-128 characters of letters, digits and _ : . -"
        )
    dedup = entry.deduplication_id
    if not isinstance(dedup, str) or not dedup or len(dedup) > MAX_DEDUPLICATION_ID_LENGTH:
        raise OrderedEventError(
            f"deduplication_id must be 1-{MAX_DEDUPLICATION_ID_LENGTH} characters"
        )


def publish_ordered_events(
    entries: list[OrderedEvent],
    *,
    event_bus_name: str | None = None,
) -> list[str | None]:
    """Publish events that a FIFO subscriber must see in order per group.

    The ONE way an ordered event (the TAMS store events) is published. Each entry names
    ``event_group_id`` (the group a FIFO subscriber orders: one per watched source,
    ``{connector_id}:{source_ref}``) and ``deduplication_id`` (a deterministic id per
    delivery or observation); the helper validates both and publishes through the
    shared transport (:func:`_send`), so the rejected-entry check, the
    ``PublishFailed`` and ``PublishDeduplicated`` metrics and the classic fallback apply.

    On EventsV2 the keys are the entry's ``SystemMetadata.EventGroupId`` and
    ``SystemMetadata.DeduplicationId`` (never the source's default aggregate group, and
    never the per-event-id dedup key :func:`publish_event` uses). They also stay in
    ``detail``, which the pipeline gate reads and the classic transport carries.

    A group never goes out of order on a partial rejection: each ``PutEvents`` call
    carries at most one entry per group, and a group stops at its first failed entry
    (see :func:`_publish_in_group_order`).
    Raises:
        OrderedEventError: before anything is published, when any entry's keys are
            missing or malformed (a programming error, never a store input).

    Returns:
        One event id per entry, ``None`` for an entry that was not published.
    """
    for entry in entries:
        _check_ordered(entry)
    items: list[_Outgoing | None] = []
    for entry in entries:
        event = replace(
            entry.event,
            event_group_id=entry.event_group_id,
            deduplication_id=entry.deduplication_id,
        )
        try:
            item = _outgoing_from_event(event, event_bus_name=event_bus_name)
        except Exception:
            logger.warning("Failed to envelope event: %s", event, exc_info=True)
            item = None
        if item is not None:
            item = replace(item, group_id=entry.event_group_id, dedup_id=entry.deduplication_id)
        items.append(item)
    return _publish_in_group_order(
        items, [entry.event_group_id for entry in entries], event_bus_name=event_bus_name
    )


def _publish_in_group_order(
    items: list[_Outgoing | None], groups: list[str], *, event_bus_name: str | None
) -> list[str | None]:
    """Publish so that no entry of a group is accepted after an earlier one failed.

    ``PutEvents`` judges each entry on its own, so in one call a later entry of a group
    can be accepted while an earlier one is rejected. The caller retries the rejected
    one, which then reaches the FIFO subscriber after the later one: the group is out of
    order. So each call carries at most one entry per group, the group's oldest unsent
    one, and a group stops at its first failure: that entry and every later one of the
    group answer ``None``, and the caller's retry sends them again in order. A TAMS call
    is mostly one event per watched source, so this is usually one call.

    An entry that could not be enveloped (``None``) stops its group the same way.
    """
    answers: list[str | None] = [None] * len(items)
    queues: dict[str, list[int]] = {}
    for index, group in enumerate(groups):
        queues.setdefault(group, []).append(index)
    while True:
        for group, indexes in queues.items():
            if indexes and items[indexes[0]] is None:
                queues[group] = []
        wave = [indexes[0] for indexes in queues.values() if indexes]
        if not wave:
            return answers
        sent = [items[i] for i in wave]
        verdicts = _send([item for item in sent if item is not None], event_bus_name=event_bus_name)
        for index, item, accepted in zip(wave, sent, verdicts, strict=True):
            if accepted and item is not None:
                answers[index] = item.event_id
                queues[groups[index]] = queues[groups[index]][1:]
            else:
                queues[groups[index]] = []


#: An enveloped event whose identity is fixed. Publishing the same one again is a
#: duplicate of one event (same ``event_id``, so the same EventsV2 ``DeduplicationId``),
#: never a second event. The transactional outbox stores these.
PreparedEvent = _Outgoing


def prepare_event(event: Any) -> PreparedEvent:
    """Envelope a domain event dataclass now, without publishing it.

    The same envelope :func:`publish_event` adds (a fresh ``event_id`` and
    ``timestamp``, the request's tenant, correlation and actor), plus the EventsV2
    group. Works whether or not a bus is configured, so a write can record the event
    in the same transaction and publish it after the commit.
    """
    detail = asdict(event)
    detail.pop("source", None)
    detail.pop("detail_type", None)
    event_id = _stamp_envelope(detail, overwrite=True)
    attach_activity(event, detail)
    return _outgoing(
        event.source,
        event.detail_type,
        detail,
        event_id=event_id,
        group_by=getattr(type(event), "event_group_by", NOT_DECLARED),
    )


def prepare_detail(
    source: str,
    detail_type: str,
    detail: Mapping[str, Any],
    *,
    tenant_id: str | None = None,
    group_by: str | None = NOT_DECLARED,
) -> PreparedEvent:
    """Envelope a dict-shaped event now, without publishing it (see :func:`prepare_event`).

    The envelope :func:`publish_detail` adds, keeping every value the caller set.
    """
    payload = dict(detail)
    event_id = _stamp_envelope(payload, overwrite=False, tenant_id=tenant_id)
    return _outgoing(source, detail_type, payload, event_id=event_id, group_by=group_by)


def publish_prepared(
    events: list[PreparedEvent], *, event_bus_name: str | None = None
) -> list[bool]:
    """Publish prepared events as they are; one acceptance verdict per event.

    A repeat of an accepted event within the EventsV2 deduplication window comes back
    ``DEDUPLICATED``, which counts as accepted. All ``False`` when no bus is configured.
    """
    return _send(list(events), event_bus_name=event_bus_name)


REQUIRED_EVENT_FIELDS = (
    "event_id",
    "tenant_id",
    "correlation_id",
    "timestamp",
    "performed_by",
)


def validate_event_detail(detail: dict[str, Any]) -> list[str]:
    """Validate that event detail contains all required envelope fields.

    Args:
        detail: Event detail dictionary.

    Returns:
        List of missing field names (empty if valid).
    """
    return [field for field in REQUIRED_EVENT_FIELDS if not detail.get(field)]


def publish_realtime(
    *,
    source: str,
    tenant_id: str,
    channels: list[str],
    message_type: str,
    payload: dict[str, Any],
    coalesce_key: str | None = None,
    event_bus_name: str | None = None,
) -> str | None:
    """Publish a realtime WebSocket message envelope (``RealtimePublishRequested``).

    The generalized realtime transport (notifications domain) consumes this
    envelope from the central bus and fans ``{type, **payload}`` out to every
    WebSocket connection subscribed to each channel — so ANY domain can push
    live updates without adding code to the notifications service.

    Contract:
        - ``source``: the publishing domain's ``EventSources`` constant.
        - ``channels``: typed, tenant-scoped channels ``{domain}:{scope}:{id}``.
          Subscription-side authorization: ``{domain}:tenant:{tenantId}`` is
          authorized for same-tenant connections generically; any other scope
          requires a per-domain subscribe-authorizer hook (fail-closed).
        - ``message_type``: the wire ``type`` (e.g. ``connector.queue_stats``).
        - ``coalesce_key``: optional burst-collapse key. The fanout keeps only
          the LATEST payload per ``(channel, type, coalesce_key)`` within a
          delivery batch — producers emitting high-frequency gauges should set
          it (e.g. the connector id) so floods collapse instead of storming
          subscribers. Omit for discrete messages that must all be delivered.

    Fire-and-forget like :func:`publish_event`; returns the event id or None.
    """
    if not _bus_configured(event_bus_name) or not tenant_id or not channels:
        return None

    event_id = str(uuid.uuid4())
    ctx = get_request_context()
    detail: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tenant_id": tenant_id,
        "channels": list(channels),
        "message_type": message_type,
        "payload": payload,
    }
    if coalesce_key:
        detail["coalesce_key"] = coalesce_key
    if ctx.correlation_id:
        detail["correlation_id"] = ctx.correlation_id
    performed_by = _resolve_performed_by(ctx)
    if performed_by:
        detail["performed_by"] = performed_by

    # Grouped by the first channel: the fan-out coalesces per channel, so that is
    # the unit whose order a FIFO subscriber should keep.
    item = _Outgoing(
        source=source,
        detail_type="RealtimePublishRequested",
        detail_json=json.dumps(detail, default=str),
        event_id=event_id,
        group_id=group_key(tenant_id, "channel", channels[0]),
    )
    return event_id if _send([item], event_bus_name=event_bus_name)[0] else None
