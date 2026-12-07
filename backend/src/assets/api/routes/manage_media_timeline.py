"""PUT /assets/<asset_id>/media-timeline — a connector reports what media a source has.

The connector Worker that owns a live-source asset reports one observation per
``observe``; the server folds it into the stored timeline (:mod:`domain.media_timeline`)
so a racing or reordered write never moves it backwards, and stamps ``headUpdatedAt``
itself. Live / stalled / complete is derived on every read and never stored. An
observation may carry ``availableFrom`` (the earliest instant the store still holds), which
only ever moves later and is clamped to the head (and the end, once complete).

The first write, and every change between open, stalled and complete, publishes
``AssetMediaTimelineChanged`` (a head advance does not). Open / complete re-projects the
asset into search; ``stalled`` is for pipelines and the live UI. A stall is noticed by the
observation that finds the head unchanged past the connector's ``stallAfterSeconds``
(default: ``domain.media_timeline.stall_after_seconds``), so the state is stored as
announced and compared on every write, even one that moves nothing.

Every write to a SOURCE asset (one that is not itself derived) also announces the
analysis **windows** its head now covers (:mod:`domain.media_windows`): one
``MediaWindowReady`` per window, placed on the derived asset whose range covers it or on
the source itself, with a deterministic event id and execution name so a re-announced
window starts nothing twice. The windows are announced before the timeline (and its
``window_cursor``) is written: a write that then loses the race re-plans from the stored
cursor, so a window may be announced twice but never lost.

A source met while it is **open** is analysed from now: its first write places the cursor
on the grid line at or before the head, so the first window announced is the first one to
complete after watching began, and a store's days of history start no runs by surprise. A
source that is already **complete** on its first write (a finished recording watched on
purpose) is finite and wanted whole, so its windows run from its start.

The answer says what this write announced, so the writer can report it without another
read: ``windowsAnnounced`` (how many windows this write announced; 0 for a derived asset
and for a write that reached no new grid line) and ``windowCursor`` (how far the source
has been announced for analysis, ns as a decimal string; ``null`` until the first window
is planned).

Who may write: the route's service capability (``assets.media-timeline:write``) is
checked by the authorizer and again here, and the caller must be the Worker of the
connector the asset belongs to (``callerConnectorId`` from the signed identity, compared
with the asset's ``connector_id``). Absent that identity the write is refused. The one
alternative is a live-source node (``assets.live-sources:write``, the TAMS pipeline
nodes): its request names ``connectorId``, which must be the asset's own connector, one
that was not deleted.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.caller_connector import (
    caller_connector_id,
    is_live_source_node,
    live_source_node_connector,
)
from domain.events import AssetMediaTimelineChanged
from domain.media_timeline import (
    MAX_WINDOW_SECONDS,
    MEDIA_TIMELINE_CONFLICT,
    MIN_WINDOW_SECONDS,
    NS_PATTERN,
    MediaTimelineConflict,
    MediaTimelineInvalid,
    Observation,
    merge_media_timeline,
    parse_ns,
    stored_shape,
    timeline_wire,
)
from domain.media_windows import Window, grid_windows, place, window_ns_of
from domain.source_location import in_trash
from handler import app, tracer
from infra.repositories import AssetRepository, MediaTimelineRaced
from pydantic import Field

from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.events import publish_detail, publish_event
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: The service capability this route requires (granted to connector Workers only).
MEDIA_TIMELINE_WRITE = "assets.media-timeline:write"

#: One Worker owns an asset, so overlap is rare (a retried observe meeting the next
#: one); a few re-reads absorb it.
_ATTEMPTS = 4


class MediaClockIn(BaseRequest):
    """How the timeline's media time maps to wall time (``domain.media_timeline``)."""

    kind: str
    offset_seconds: float | None = None


class PutMediaTimelineRequest(BaseRequest):
    """One observation. ns as decimal strings; ``end: null`` = open (or reopen)."""

    start: str = Field(..., pattern=NS_PATTERN)
    head: str = Field(..., pattern=NS_PATTERN)
    end: str | None = Field(default=None, pattern=NS_PATTERN)
    segment_duration: float | None = Field(default=None, gt=0, le=3600)
    #: Seconds between this writer's reports (a poll connector's tick interval).
    report_interval: float | None = Field(default=None, gt=0, le=86400)
    #: The analysis window size (``domain.media_windows``); kept once set.
    window_seconds: int | None = Field(default=None, ge=MIN_WINDOW_SECONDS, le=MAX_WINDOW_SECONDS)
    #: How media time maps to wall time: ``{kind: epoch_utc|epoch_tai|unknown, offsetSeconds?}``.
    clock: MediaClockIn | None = None
    #: The connector's stall threshold in seconds; kept once set. Unset: the default rule.
    stall_after_seconds: float | None = Field(default=None, gt=0, le=86400)
    #: The earliest instant the store still holds media for. Only moves later; a value
    #: below the stored one (or below ``start``) is ignored, one past ``head`` is clamped.
    available_from: str | None = Field(default=None, pattern=NS_PATTERN)
    #: The connector a live-source node acts for (required for one; a Worker's is its own).
    connector_id: str | None = Field(default=None, max_length=128)


def _authorize(ctx, core: dict, connector_id: str | None = None) -> None:
    if is_live_source_node(ctx):
        if live_source_node_connector(ctx, core, connector_id) is None:
            raise ForbiddenError(
                "A live-source node writes the media timeline only for the asset's own connector"
            )
        return
    if getattr(ctx, "is_service", False) is not True or not ctx.has_permission(
        MEDIA_TIMELINE_WRITE
    ):
        raise ForbiddenError(f"Writing a media timeline requires {MEDIA_TIMELINE_WRITE}")
    caller = caller_connector_id(ctx)
    if caller is None:
        raise ForbiddenError("A media timeline is written only by a connector Worker")
    if caller != core.get("connector_id"):
        raise ForbiddenError("This asset belongs to another connector")


@app.put("/assets/<asset_id>/media-timeline")
@tracer.capture_method
def put_media_timeline(asset_id: str):
    """Fold one observation into the asset's ``media_timeline``."""
    ctx = get_current_context()
    body = parse_request_body(app, PutMediaTimelineRequest)
    observation = Observation(
        start=body.start,
        head=body.head,
        end=body.end,
        segment_duration=body.segment_duration,
        report_interval=body.report_interval,
        window_seconds=body.window_seconds,
        clock=None if body.clock is None else body.clock.model_dump(exclude_none=True),
        stall_after_seconds=body.stall_after_seconds,
        available_from=body.available_from,
    )

    stored: dict | None = None
    windows: list[Window] = []
    for _ in range(_ATTEMPTS):
        core = _repository.find_meta_core(ctx.tenant_id, asset_id)
        if in_trash(core):
            raise NotFoundError(f"Asset {asset_id} not found")
        _authorize(ctx, core, body.connector_id)
        current = core.get("media_timeline")
        try:
            merged, changed = merge_media_timeline(current, observation, now_iso=utc_iso())
        except MediaTimelineInvalid as exc:
            return error_response(status_code=400, code="VALIDATION_ERROR", message=str(exc))
        except MediaTimelineConflict as exc:
            return error_response(status_code=409, code=MEDIA_TIMELINE_CONFLICT, message=str(exc))
        windows = _plan_windows(ctx.tenant_id, core, current, merged)
        if windows:
            _announce_windows(ctx.tenant_id, core, windows, timeline=merged)
        if not changed and not windows:
            stored = current
            break
        revision = core.get("media_timeline_rev")
        try:
            _repository.put_media_timeline(
                ctx.tenant_id,
                asset_id,
                merged,
                expected_revision=None if revision is None else int(revision),
            )
        except MediaTimelineRaced:
            continue
        stored = merged
        state = str(merged["announced_state"])
        previous = None if current is None else stored_shape(current)["announced_state"]
        if state != previous:
            logger.info(
                "media timeline state changed",
                extra={"asset_id": asset_id, "state": state, "previous_state": previous},
            )
            publish_event(
                AssetMediaTimelineChanged(
                    asset_id=asset_id,
                    tenant_id=ctx.tenant_id,
                    connector_id=str(core.get("connector_id") or ""),
                    state=state,
                    previous_state=previous,
                    start=str(merged["start"]),
                    end=merged.get("end"),
                    source_asset_id=str(core.get("source_asset_id") or ""),
                    derived=bool(core.get("source_asset_id")),
                )
            )
        break
    else:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="The media timeline kept changing under this write; retry it",
        )

    cursor = (stored or {}).get("window_cursor")
    return json_response(
        data={
            "assetId": asset_id,
            "mediaTimeline": timeline_wire(stored, now_iso=utc_iso()),
            "windowsAnnounced": len(windows),
            "windowCursor": None if cursor is None else str(cursor),
        },
        convert_case=False,
    )


# --- windows -----------------------------------------------------------------------------


def _plan_windows(tenant_id: str, core: dict, current: dict | None, merged: dict) -> list[Window]:
    """The windows this write makes ready, placed; advances ``merged["window_cursor"]``.

    A derived asset announces none: its media is its source's, whose windows are placed
    onto it. Nothing is announced for an asset whose head has not reached a grid line.
    The first write of an open source starts the cursor at the head (see the module
    docstring); of a complete one, at its start.
    """
    if core.get("source_asset_id"):
        return []
    cursor_raw = (current or {}).get("window_cursor")
    cursor = None if cursor_raw is None else parse_ns(cursor_raw, "stored window_cursor")
    first_write = cursor is None
    head = parse_ns(merged["head"], "head")
    end = None if merged.get("end") is None else parse_ns(merged["end"], "end")
    window_ns = window_ns_of(merged.get("window_seconds"))
    if first_write and end is None:
        cursor = head - head % window_ns
    pieces, new_cursor = grid_windows(
        cursor=cursor,
        start=parse_ns(merged["start"], "start"),
        head=head,
        end=end,
        window_ns=window_ns,
    )
    if new_cursor is not None:
        merged["window_cursor"] = str(new_cursor)
    if not pieces:
        return []
    ranges = _covering_ranges(tenant_id, core["asset_id"], pieces[0][0], pieces[-1][1])
    windows = place(
        pieces,
        source_asset_id=core["asset_id"],
        ranges=ranges,
        source_had_windows=bool((current or {}).get("source_windowed")),
    )
    if any(w.asset_id == core["asset_id"] for w in windows):
        merged["source_windowed"] = True
    return windows


def _covering_ranges(tenant_id: str, source_asset_id: str, start: int, end: int) -> list[dict]:
    """The derived assets whose range meets ``[start, end)``, as ``place()`` wants them:
    ``[{asset_id, rule_id, start, end}]`` (ns ints), oldest start first.

    From the source's ``DERIVED#`` claims, per rule and by time range, strongly
    consistent (R7; requirements problem 12). Reads O(rules + cuts starting inside the
    span); the source's incoming edges — one per derived asset it ever had — are not
    read at all.
    """
    out: list[dict] = []
    for rule_id in _repository.list_derived_rules(tenant_id, source_asset_id):
        for claim in _repository.find_derived_claims_meeting(
            tenant_id, source_asset_id, rule_id=rule_id, start=start, end=end
        ):
            out.append(
                {
                    "asset_id": str(claim["derived_asset_id"]),
                    "rule_id": str(claim.get("rule_id") or rule_id),
                    "start": int(claim["start"]),
                    "end": int(claim["end"]),
                }
            )
    out.sort(key=lambda r: (r["start"], r["asset_id"]))
    return out


def _announce_windows(
    tenant_id: str, core: dict, windows: list[Window], *, timeline: dict | None = None
) -> None:
    """One ``MediaWindowReady`` per window, with the id a trigger dedups on.

    Carries what a node needs to stage the window without reading the asset (R9):
    ``timeline_start`` (where ``asset_id``'s own timeline starts: a derived asset's
    derivation start, else the source's start — the zero that range-relative results
    are placed against), ``live`` (the media is read through the connector, not a
    file) and ``derived`` (the window is placed on a derived asset). ``timeline`` is
    the merged timeline of this write.
    """
    source_start = str((timeline or core.get("media_timeline") or {}).get("start") or "")
    for w in windows:
        detail = {
            # No execution_name: every window pipeline receives this event, and a shared
            # pre-minted name made their runs one execution row (EXEC#{name} per
            # tenant). Each trigger names its run from event_id and its own pipeline
            # id instead, which still starts a re-announced window once.
            "event_id": f"evt-{w.window_id}",
            "tenant_id": tenant_id,
            "asset_id": w.asset_id,
            "source_asset_id": core["asset_id"],
            "connector_id": str(core.get("connector_id") or ""),
            "source_ref": str(core.get("source_ref") or ""),
            "window_id": w.window_id,
            "range": {"start": str(w.start), "end": str(w.end)},
            "media_type": str(core.get("asset_type") or ""),
            "first_window": w.first_window,
            "timeline_start": (
                str(w.timeline_start) if w.timeline_start is not None else source_start
            ),
            "live": bool(core.get("source_ref")),
            "derived": w.asset_id != core["asset_id"],
        }
        if w.rule_id:
            detail["rule_id"] = w.rule_id
        publish_detail(
            source=EventSources.ASSETS,
            detail_type=EventTypes.MEDIA_WINDOW_READY,
            detail=detail,
            tenant_id=tenant_id,
        )
    logger.info(
        "media windows announced",
        extra={
            "asset_id": core["asset_id"],
            "windows": len(windows),
            "first": str(windows[0].start),
            "last": str(windows[-1].end),
        },
    )
