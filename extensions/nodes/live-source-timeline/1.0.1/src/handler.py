"""live-source-timeline 1.0.2: a TAMS media event becomes the source's timeline and its
derived assets (live-source).

The Default TAMS Pipeline's media step, on ``TamsFlowSegmentsAdded`` or ``TamsSourceIdle``
(declared as the trigger's ``event_params``, so they arrive on this node's input as
``params``):

1. **Reads** the source asset (its timeline) and the watched source's entry of
   ``GET /connectors/{id}/sources`` (its derivation settings, ``writeSince``,
   ``playingExternalId`` and ``playingFlowIds``).
2. **The first write** (no timeline yet), once per source: the first segment of each
   playing flow and the first playing flow's document, with the read integration (2
   store requests for a muxed source, 3 for a split one). ``start`` is the earliest
   first start, ``availableFrom`` the latest, ``segmentDuration`` the flow's.
3. **Every write** sends ``head = max(event head, stored head)``, the stored start and
   the event's ``report_interval``. ``TamsSourceIdle {complete}`` also sets the end to
   that head. A ``409 MEDIA_TIMELINE_CONFLICT`` for an event at or before the newly
   stored head is a no-op (``skipped: older_event``); any other refusal fails the run.
4. **Derived ranges.** The ranges the move from the stored head ``h0`` to the head meet
   (``reprocess_from`` replaces ``h0`` on an operator's republish), at most 24 a
   run: when more are due the head written stops at the last range's end, so the next
   run continues from there. Each is minted (``POST /assets`` ``derivedFrom``, with the
   origin rendition, idempotent) and its timeline written by the same rules.

5. **Write-back recovery** (1.0.1). A closed range whose own store Source a run left
   short (the closing run's append bound, an outage) or never wrote is touched by no
   later event, because each run covers only the move from the stored head. So once per
   :data:`RECOVERY_EVERY_NS` of media the head moves through, and on
   ``TamsSourceIdle {complete}``, the node checks a bounded set of closed write-back
   ranges (:func:`recovery_picks`: the newest two and a slice of the older ones that
   rotates with the head, so every range is checked in turn) and passes the first one
   without an attached own store Source (``sourceRenditions``) on as ``recovered``, at
   most :data:`RECOVERY_MAX` a run. ``derived-source-write`` appends a bounded part of
   it and ``derived-source-attach`` attaches it once covered. 1.0.2: the slice stays on
   the same older ranges for :data:`RECOVERY_DWELL` checks, so a range found there is
   passed on again until ``derived-source-write`` (8 posts a run) has finished it, and
   a check reads :data:`RECOVERY_CHECKS` ranges. Only ranges inside the registered span
   (``derivedRanges``) that the origin still holds whole (``availableFrom``) are
   checked, and a failed check read skips recovery for the run (logged) rather than
   failing it, so a group is never held behind a recovery read.

The output lists every derived asset with what ``derived-source-write``'s batch rule
needs (``previous_head``, ``head``, ``range_start``, ``opened``, ``closed``,
``segment_duration``) and ``write_back`` (the range ends after the source's
``writeSince``: 1.0.0 required it to start there, so the range open when write-back was
turned on never got its own store Source), and ``any_write_back`` for the branch after
it. Ids and counts only: no URL, token or secret.
"""

from __future__ import annotations

from typing import Any, NoReturn

from medialake_node_core import redaction
from medialake_node_core.service_urls import get_base_url
from shared_utilities.live_sources.derivation import (
    MAX_RANGES_PER_RUN,
    NANOS,
    DerivedRange,
    RuleError,
    derived_timeline,
    range_label,
    ranges_meeting,
    ranges_through,
    rules_from,
    window_seconds_from,
)
from shared_utilities.tams.nodes import (
    Platform,
    PlatformCallError,
    StoreAccessError,
    ns,
    open_store,
    optional_ns,
    segment_duration_ns,
)

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda, without the layer on the path
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )

CONFLICT = "MEDIA_TIMELINE_CONFLICT"
IDLE_COMPLETE = "complete"

#: Media time between write-back recovery checks: a check runs when the head crosses a
#: multiple of it (about 12 an hour on a live source).
RECOVERY_EVERY_NS = 300 * NANOS
#: Derived assets one check reads (two platform calls each, about 0.45 s a range on
#: a test deployment), and how many of them are always the newest closed ranges; the rest rotate
#: through the older ones.
RECOVERY_CHECKS = 10
RECOVERY_NEWEST = 2
#: Checks the rotating slice stays on the same older ranges. derived-source-write gives
#: a recovered range 8 posts of 25 segments a run, and an hour of 7 s segments on a
#: video and an audio Flow is about 42 posts, so a found hour is finished in 6 checks.
#: A full pass over N older ranges takes ``N / 8 * 6`` checks (about 6 hours of media
#: for a four-day-old hourly source); the newest two are checked every time.
RECOVERY_DWELL = 6
#: Ranges passed on as ``recovered`` per run (each costs ``derived-source-write`` one
#: range's worth of appends).
RECOVERY_MAX = 1


# ----------------------------------------------------------------------- plumbing


def _params(inputs: NodeInput) -> dict[str, Any]:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = data.get("params")
    return dict(params) if isinstance(params, dict) else {}


def _required(params: dict[str, Any], name: str) -> str:
    value = str(params.get(name) or "").strip()
    if not value:
        raise NodePermanentError(
            f"the trigger declares no {name}: its event_params must name every TAMS envelope "
            "field this node reads"
        )
    return value


def _platform(ctx: NodeContext, connector_id: str) -> Platform:
    try:
        return Platform(ctx.http, get_base_url(), connector_id=connector_id)
    except (RuntimeError, PlatformCallError) as exc:
        raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _register_secret(value: str) -> None:
    red = redaction.current()
    if red is not None:
        red.register(value, label="tams-integration")


def _store(platform: Platform) -> Any:
    try:
        return open_store(
            platform, platform.get_connector(), write=False, register=_register_secret
        )
    except StoreAccessError as exc:
        raise NodePermanentError(f"{exc.code}: {exc.message}") from None
    except PlatformCallError as exc:
        _raise(exc, "the connector's read integration could not be used")


# ------------------------------------------------------------------- first write


def first_write(store: Any, playing_flow_ids: list[str]) -> dict[str, Any]:
    """``start``, ``available_from`` and ``segment_duration`` from the playing flows'
    first segments and the first playing flow's document (2.3.0's ``observe`` rules)."""
    if not playing_flow_ids:
        raise NodeTransientError(
            "the watched source has no playing flows yet: its registration or first "
            "renditions snapshot has not been stored"
        )
    firsts = []
    for flow_id in playing_flow_ids:
        segment = store.client.get_first_segment(flow_id)
        if segment is None:
            raise NodeTransientError("WAITING_FOR_TAMS_MEDIA: a playing flow has no segments yet")
        firsts.append(segment)
    start = min(s.timerange.start.total_nanoseconds for s in firsts)
    available_from = max(s.timerange.start.total_nanoseconds for s in firsts)
    first = firsts[0]
    duration = segment_duration_ns(
        store.client.get_flow(playing_flow_ids[0]),
        fallback_span_ns=first.timerange.end.total_nanoseconds
        - first.timerange.start.total_nanoseconds,
    )
    return {"start": start, "available_from": available_from, "segment_duration_ns": duration}


# ---------------------------------------------------------------------- writing


def _write(
    platform: Platform, asset_id: str, body: dict[str, Any], *, event_head: int
) -> tuple[dict[str, Any] | None, bool]:
    """Write one timeline: ``(answer's mediaTimeline, written)``; ``written`` False for an
    older event's conflict (a no-op)."""
    try:
        answer = platform.put_media_timeline(asset_id, body)
    except PlatformCallError as exc:
        if exc.status == 409 and exc.code == CONFLICT:
            try:
                current = (platform.get_asset(asset_id).get("mediaTimeline")) or {}
            except PlatformCallError as read:
                _raise(read, f"asset {asset_id} could not be read after a conflict")
            stored_head = optional_ns(current.get("head"), "mediaTimeline.head") or 0
            stored_end = optional_ns(current.get("end"), "mediaTimeline.end")
            if event_head <= stored_head or (stored_end is not None and event_head <= stored_end):
                return current, False
            raise NodePermanentError(
                f"asset {asset_id}'s timeline refused the write: {exc.message}"
            ) from None
        if exc.status == 409:
            raise NodeTransientError(
                f"asset {asset_id}'s timeline kept changing: {exc.message}"
            ) from None
        _raise(exc, f"asset {asset_id}'s timeline could not be written")
    return answer.get("mediaTimeline"), True


def _due_ranges(
    rules: list, *, start: int, head: int, h0: int | None, end: int | None
) -> tuple[list[DerivedRange], bool]:
    """The derived ranges a move from ``h0`` to ``head`` touches, oldest first, at
    most :data:`MAX_RANGES_PER_RUN`; and whether more were due."""
    after = h0 if h0 is not None else (head if end is None else None)
    new, _ = ranges_through(rules, start=start, head=head, after=after, limit=10_000)
    since = h0 if h0 is not None else head
    found: dict[tuple[str, int], DerivedRange] = {(r.rule.rule_id, r.start): r for r in new}
    for derived in ranges_meeting(rules, start=max(min(since, head), start), end=head):
        found.setdefault((derived.rule.rule_id, derived.start), derived)
    ordered = sorted(found.values(), key=lambda r: (r.start, r.rule.rule_id))
    ordered = [r for r in ordered if r.start <= head]
    return ordered[:MAX_RANGES_PER_RUN], len(ordered) > MAX_RANGES_PER_RUN


# ------------------------------------------------------------- write-back recovery


def write_back(item: DerivedRange, write_since: int | None) -> bool:
    """Whether a range gets its own store Source: it ends after ``writeSince``.

    The range open when write-back was turned on is included: its media before
    ``writeSince`` is still in the store, and the Source registers it by reference.
    """
    return write_since is not None and item.end > write_since


def recovery_due(*, h0: int | None, head: int, idle_kind: str | None) -> bool:
    """A recovery check runs when the head crosses a :data:`RECOVERY_EVERY_NS` multiple,
    and on ``TamsSourceIdle {complete}`` (a stopped source's head no longer moves)."""
    if h0 is None:
        return False
    if idle_kind == IDLE_COMPLETE:
        return True
    return head // RECOVERY_EVERY_NS > h0 // RECOVERY_EVERY_NS


def _spans(asset: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """``{rule id: (from, until)}``: each rule's registered span (``derivedRanges``)."""
    out: dict[str, tuple[int, int]] = {}
    for item in asset.get("derivedRanges") or []:
        if not isinstance(item, dict) or not item.get("ruleId"):
            continue
        try:
            out[str(item["ruleId"])] = (
                ns(item.get("from"), "from"),
                ns(item.get("until"), "until"),
            )
        except ValueError:
            continue
    return out


def recovery_candidates(
    rules: list,
    spans: dict[str, tuple[int, int]],
    *,
    write_since: int | None,
    available_from: int,
    closed_before: int,
    exclude: set[tuple[str, int]],
) -> list[DerivedRange]:
    """The write-back ranges a recovery check may visit, newest first.

    Closed before this run (end at or before ``closed_before``), registered (inside the
    rule's span), held whole by the origin (start at or after ``available_from``, so
    the range can still be covered) and not already in this run.
    """
    if write_since is None:
        return []
    out: list[DerivedRange] = []
    for rule in rules:
        span = spans.get(rule.rule_id)
        if span is None:
            continue
        lo, hi = max(span[0], available_from), min(span[1], closed_before)
        if lo >= hi:
            continue
        for item in ranges_meeting([rule], start=lo, end=hi):
            if (
                lo <= item.start
                and item.end <= hi
                and write_back(item, write_since)
                and (rule.rule_id, item.start) not in exclude
            ):
                out.append(item)
    return sorted(out, key=lambda r: (r.end, r.rule.rule_id), reverse=True)


def recovery_picks(candidates: list[DerivedRange], *, head: int) -> list[DerivedRange]:
    """At most :data:`RECOVERY_CHECKS` candidates: the newest :data:`RECOVERY_NEWEST`
    (where a range just left short is), then a slice of the older ones that moves on by
    one slice every :data:`RECOVERY_DWELL` checks, so a range found in it is passed on
    again until it is finished, and every range is visited within
    ``len / slice * RECOVERY_DWELL`` checks."""
    newest = candidates[:RECOVERY_NEWEST]
    older = candidates[RECOVERY_NEWEST:]
    width = min(RECOVERY_CHECKS - len(newest), len(older))
    if width <= 0:
        return newest
    first = (head // (RECOVERY_EVERY_NS * RECOVERY_DWELL)) * width % len(older)
    return newest + [older[(first + i) % len(older)] for i in range(width)]


def _edge_origin(derived: dict[str, Any]) -> str | None:
    """The origin rendition external id the derived asset's ``DERIVED_FROM`` edge names."""
    for edge in derived.get("relationships") or []:
        if isinstance(edge, dict) and edge.get("edgeType") == "DERIVED_FROM":
            origin = (edge.get("metadata") or {}).get("originRendition") or {}
            if origin.get("externalId"):
                return str(origin["externalId"])
    origin = (derived.get("derivation") or {}).get("originRendition") or {}
    return str(origin["externalId"]) if origin.get("externalId") else None


def _recover(
    ctx: NodeContext,
    platform: Platform,
    picks: list[DerivedRange],
    *,
    asset_id: str,
    playing_external_id: str | None,
) -> tuple[list[tuple[DerivedRange, str, str]], int]:
    """``([(range, derived asset id, decision)], checked)``: the picked ranges without an
    attached own store Source, at most :data:`RECOVERY_MAX`. A read that fails ends the
    check for this run (logged): recovery never fails or holds the source's run."""
    found: list[tuple[DerivedRange, str, str]] = []
    checked = 0
    for item in picks:
        if len(found) >= RECOVERY_MAX:
            break
        try:
            derived_id, decision = platform.register_derived(
                source_asset_id=asset_id,
                rule_id=item.rule.rule_id,
                method=item.rule.method,
                start=item.start,
                end=item.end,
                label=range_label(item),
                origin_external_id=playing_external_id,
            )
            derived = platform.get_asset(derived_id)
        except PlatformCallError as exc:
            ctx.logger.warning(
                "live-source-timeline: write-back recovery check stopped for this run",
                extra={
                    "asset_id": asset_id,
                    "range_start": str(item.start),
                    "status": exc.status,
                    "code": exc.code,
                },
            )
            break
        checked += 1
        if derived.get("sourceRenditions"):
            continue
        edge_origin = _edge_origin(derived)
        if edge_origin and playing_external_id and edge_origin != playing_external_id:
            # derived-source-write mirrors the playing rendition; this range was cut from
            # another one, so it is left for an operator rather than mirrored wrongly.
            ctx.logger.warning(
                "live-source-timeline: an unattached range was cut from another rendition",
                extra={"asset_id": derived_id, "origin_external_id": edge_origin},
            )
            continue
        found.append((item, derived_id, decision))
    return found, checked


def _clock(source: dict[str, Any]) -> dict[str, Any]:
    """The watched source's clock ``{kind, offsetSeconds?}``. A source with none has not
    been stamped by its connector's worker yet (it stamps on every tick): the run fails
    rather than cut hours on a guessed clock."""
    clock = source.get("clock")
    if not isinstance(clock, dict) or not clock.get("kind"):
        raise NodePermanentError(
            "SOURCE_CLOCK_MISSING: the watched source has no clock yet; the connector's "
            "worker records it on its next tick"
        )
    return dict(clock)


# ---------------------------------------------------------------------- handler


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    params = _params(inputs)
    connector_id = _required(params, "connector_id")
    source_ref = _required(params, "source_ref")
    asset_id = _required(params, "asset_id")
    try:
        event_head = ns(params.get("head"), "head")
        reprocess_from = optional_ns(params.get("reprocess_from"), "reprocess_from")
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from None
    idle_kind = str(params.get("idle_kind") or "") or None
    report_interval = params.get("report_interval")

    platform = _platform(ctx, connector_id)
    try:
        asset = platform.get_asset(asset_id)
        source = platform.watched_source(source_ref)
    except PlatformCallError as exc:
        _raise(exc, "the source asset or its watched source could not be read")
    config = source.get("config") if isinstance(source.get("config"), dict) else {}
    # The connector's store clock, as its worker stamps it on the watched source: where
    # UTC midnight falls on this timeline (the hour boundaries and their labels), and
    # what every reader turns media time into wall time with.
    clock = _clock(source)
    try:
        rules = rules_from(config, clock=clock)
        window_seconds = window_seconds_from(config)
    except RuleError as exc:
        raise NodePermanentError(f"SOURCE_CONFIG_INVALID: {exc}") from None
    playing_external_id = str(source.get("playingExternalId") or "") or None
    playing_flow_ids = [str(f) for f in source.get("playingFlowIds") or []]
    write_since = optional_ns(source.get("writeSince"), "writeSince")

    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), dict) else None
    body: dict[str, Any] = {}
    if timeline is None:
        found = first_write(_store(platform), playing_flow_ids)
        start, h0, stored_end = found["start"], None, None
        duration_ns = found["segment_duration_ns"]
        segment_duration = None if not duration_ns else duration_ns / NANOS
        body.update(
            {
                "availableFrom": str(min(found["available_from"], max(event_head, start))),
                "windowSeconds": window_seconds,
            }
        )
        if segment_duration:
            body["segmentDuration"] = segment_duration
    else:
        start = ns(timeline.get("start"), "mediaTimeline.start")
        h0 = ns(timeline.get("head"), "mediaTimeline.head")
        stored_end = optional_ns(timeline.get("end"), "mediaTimeline.end")
        segment_duration = timeline.get("segmentDuration")
    head = max(event_head, h0 if h0 is not None else start)
    since = h0 if reprocess_from is None else min(reprocess_from, head)

    ranges, truncated = (
        _due_ranges(
            rules,
            start=start,
            head=head,
            h0=since,
            end=head if idle_kind == IDLE_COMPLETE else None,
        )
        if rules
        else ([], False)
    )
    if truncated:
        # The rest are minted by the next run, which recomputes from the head written.
        head = max(min(head, max(r.end for r in ranges)), h0 if h0 is not None else start)
    end = head if idle_kind == IDLE_COMPLETE and not truncated else None
    if end is None and stored_end is not None and head <= stored_end:
        end = stored_end  # an event at or before a complete timeline's end reopens nothing
    body.update({"start": str(start), "head": str(head), "end": None if end is None else str(end)})
    # On every write, so a changed connector setting reaches a source that is growing.
    body["clock"] = clock
    if report_interval:
        body["reportInterval"] = report_interval
    _, written = _write(platform, asset_id, body, event_head=head)

    derived: list[dict[str, Any]] = []
    created = 0
    for item in ranges if written or reprocess_from is not None else []:
        shape = derived_timeline(item, source_start=start, head=head, source_end=end)
        if shape is None:
            continue
        try:
            derived_id, decision = platform.register_derived(
                source_asset_id=asset_id,
                rule_id=item.rule.rule_id,
                method=item.rule.method,
                start=item.start,
                end=item.end,
                label=range_label(item),
                origin_external_id=playing_external_id,
            )
        except PlatformCallError as exc:
            _raise(exc, "a derived asset could not be registered")
        created += int(decision == "new_asset")
        derived_body: dict[str, Any] = {
            "start": shape["start"],
            "head": shape["head"],
            "end": shape["end"],
            "clock": clock,
        }
        if report_interval:
            derived_body["reportInterval"] = report_interval
        if segment_duration:
            derived_body["segmentDuration"] = segment_duration
        _, derived_written = _write(
            platform, derived_id, derived_body, event_head=int(shape["head"])
        )
        derived_head = int(shape["head"])
        previous = None if since is None else min(max(since, item.start), item.end)
        derived.append(
            {
                "asset_id": derived_id,
                "decision": decision,
                "rule_id": item.rule.rule_id,
                "method": item.rule.method,
                "range": {"start": str(item.start), "end": str(item.end)},
                "range_start": str(item.start),
                "previous_head": None if previous is None else str(previous),
                "head": str(derived_head),
                "opened": since is None or since < item.start <= derived_head,
                "closed": shape["end"] is not None,
                "segment_duration": segment_duration,
                "write_back": write_back(item, write_since),
                **({} if derived_written else {"timeline_skipped": "older_event"}),
            }
        )

    recovery: dict[str, Any] = {"due": False, "checked": 0, "recovered": []}
    if (
        rules
        and written
        and timeline is not None
        and h0 is not None
        and recovery_due(h0=h0, head=head, idle_kind=idle_kind)
    ):
        recovery["due"] = True
        available_from = optional_ns(timeline.get("availableFrom"), "availableFrom") or start
        picks = recovery_picks(
            recovery_candidates(
                rules,
                _spans(asset),
                write_since=write_since,
                available_from=available_from,
                closed_before=h0,
                exclude={(r.rule.rule_id, r.start) for r in ranges},
            ),
            head=head,
        )
        found, recovery["checked"] = _recover(
            ctx, platform, picks, asset_id=asset_id, playing_external_id=playing_external_id
        )
        for item, derived_id, decision in found:
            created += int(decision == "new_asset")
            if decision == "new_asset":
                # A registered span with a hole: the mint is new, so it gets its timeline.
                shape = derived_timeline(item, source_start=start, head=head, source_end=end)
                if shape is not None:
                    _write(
                        platform,
                        derived_id,
                        {"start": shape["start"], "head": shape["head"], "end": shape["end"]},
                        event_head=int(shape["head"]),
                    )
            recovery["recovered"].append(derived_id)
            derived.append(
                {
                    "asset_id": derived_id,
                    "decision": decision,
                    "rule_id": item.rule.rule_id,
                    "method": item.rule.method,
                    "range": {"start": str(item.start), "end": str(item.end)},
                    "range_start": str(item.start),
                    "previous_head": str(item.end),
                    "head": str(item.end),
                    "opened": False,
                    "closed": True,
                    "segment_duration": segment_duration,
                    "write_back": True,
                    "recovered": True,
                }
            )

    ctx.logger.info(
        "live-source-timeline: timeline written",
        extra={
            "asset_id": asset_id,
            "connector_id": connector_id,
            "written": written,
            "derived": len(derived),
            "derived_created": created,
            "truncated": truncated,
            "recovery_checked": recovery["checked"],
            "recovered": recovery["recovered"],
        },
    )
    return NodeOutput(
        data={
            "connector_id": connector_id,
            "source_ref": source_ref,
            "source_asset_id": asset_id,
            "origin_external_id": playing_external_id,
            "tams_event_type": params.get("tams_event_type"),
            "timeline": {
                "written": written,
                "first_write": timeline is None,
                "start": str(start),
                "head": str(head),
                "end": None if end is None else str(end),
                "previous_head": None if h0 is None else str(h0),
                **({} if written else {"skipped": "older_event"}),
            },
            "segment_duration": segment_duration,
            "derived": derived,
            "derived_created": created,
            "truncated": truncated,
            "any_write_back": any(d["write_back"] for d in derived),
            "recovery": recovery,
        }
    )


__all__ = [
    "first_write",
    "handler",
    "recovery_candidates",
    "recovery_due",
    "recovery_picks",
    "write_back",
]
