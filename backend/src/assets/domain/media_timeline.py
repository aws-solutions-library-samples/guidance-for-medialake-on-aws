"""An asset's media timeline: where its media starts, how far it has grown, whether it ended.

Written by the connector worker that owns a live-source asset
(``PUT /assets/{id}/media-timeline``) and read on every asset read. Times are Unix-epoch
**nanoseconds as decimal strings** (they exceed what a JSON number carries exactly).

The writer reports what it observed; :func:`merge_media_timeline` decides what the stored
timeline becomes:

* ``start`` never moves later;
* ``head`` never moves back;
* ``end`` is set (``start <= end <= head``) to complete the asset, and set back to
  ``None`` to reopen it — accepted only when ``head`` advances past the previous ``end``.
  While complete, ``end`` moves only LATER and only onto new media past the stored
  ``head`` (the source grew and finished again between two observations — e.g. while no
  connector watched it), which is a reopen and a completion in one write;
* ``available_from`` (the earliest instant the store still holds media for: a store that
  deletes old segments moves it later) only moves LATER: an observed value is
  ``max(stored, observed)`` where ``stored`` is the stored value or ``start``, clamped to
  ``head`` and, once complete, to ``end``. A lower value is ignored, not a conflict,
  because an observation a few seconds stale must not fail the head update it carries.
  ``start`` keeps its own rule, so media coordinates (relative to ``start``) never shift;
* any regression is :class:`MediaTimelineConflict` (409 ``MEDIA_TIMELINE_CONFLICT``);
* ``head_updated_at`` is the server's clock at the write that advanced ``head``.

The writer may also declare how the timeline is divided into analysis **windows**
(``window_seconds``, see :mod:`domain.media_windows`) and how its media time maps to
wall time (``clock``: ``epoch_utc`` | ``epoch_tai`` | ``unknown``, with an optional
``offset_seconds``); both are kept on the timeline. ``source_windowed`` records that a
window has been placed on the source itself (its first one carries ``first_window``), and
``window_cursor`` is where window
announcing stopped and is advanced only by the assets service.

Liveness is a *reading* of these facts (:func:`liveness`), never stored: ``complete``
when ``end`` is set, ``stalled`` when ``head`` has not advanced for the stall threshold,
otherwise ``live``. The threshold is the writer's ``stall_after_seconds`` when it declared
one (a connector setting), else ``max(60 s, 3 x segment_duration, 2 x report_interval)``.
``report_interval`` is how often the writer reports (a poll connector's tick): a writer
that observes every five minutes is not stalled four minutes after its last report.

What the timeline *announced* is stored (``announced_state``: ``open`` | ``stalled`` |
``complete``, :func:`announced_state`). Every observation reaches the merge, even one that
moves nothing, so a stall is noticed by the next observation after the threshold and the
merge reports it as a change; the route publishes ``AssetMediaTimelineChanged`` whenever
the stored announced state differs from the one before.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

#: The wire code of every refused regression.
MEDIA_TIMELINE_CONFLICT = "MEDIA_TIMELINE_CONFLICT"

#: A non-negative integer count of nanoseconds, no sign, no leading zeros.
NS_PATTERN = r"^(0|[1-9][0-9]{0,24})$"
_NS = re.compile(NS_PATTERN)

LIVE = "live"
STALLED = "stalled"
COMPLETE = "complete"

#: The floor of the stalled threshold, and the threshold when no segment duration is known.
MIN_STALL_SECONDS = 60.0
#: Missed segments before an open timeline reads as stalled.
STALL_SEGMENTS = 3
#: Missed reports (the writer's own interval) before an open timeline reads as stalled.
STALL_REPORTS = 2

#: How the timeline's media time maps to wall time.
CLOCK_KINDS = frozenset({"epoch_utc", "epoch_tai", "unknown"})
#: Analysis window size bounds (``domain.media_windows``); the default when unset.
DEFAULT_WINDOW_SECONDS = 60
MIN_WINDOW_SECONDS = 10
MAX_WINDOW_SECONDS = 600


class MediaTimelineConflict(ValueError):
    """An observation the stored timeline refuses (a regression)."""

    code = MEDIA_TIMELINE_CONFLICT


class MediaTimelineInvalid(ValueError):
    """An observation that is inconsistent with itself (400)."""


@dataclass(frozen=True, slots=True)
class Observation:
    """One write: ns decimal strings, ``end=None`` meaning open (or a reopen)."""

    start: str
    head: str
    end: str | None = None
    segment_duration: float | None = None
    #: Seconds between the writer's reports; ``None`` keeps the stored value.
    report_interval: float | None = None
    #: The analysis window size in seconds; ``None`` keeps the stored value.
    window_seconds: int | None = None
    #: ``{"kind": epoch_utc|epoch_tai|unknown, "offset_seconds"?: float}``; ``None`` keeps.
    clock: dict | None = None
    #: The writer's stall threshold in seconds (a connector setting); ``None`` keeps the
    #: stored value, and no stored value means the default rule.
    stall_after_seconds: float | None = None
    #: The earliest instant the store still holds media for (ns string); ``None`` keeps
    #: the stored value. Only ever moves later (module docstring).
    available_from: str | None = None


def parse_ns(value: object, field: str) -> int:
    """A stored or observed ns decimal string as an ``int``."""
    text = str(value)
    if not _NS.match(text):
        raise MediaTimelineInvalid(f"{field} must be nanoseconds as a decimal string: {text!r}")
    return int(text)


def _validate(obs: Observation) -> tuple[int, int, int | None]:
    start = parse_ns(obs.start, "start")
    head = parse_ns(obs.head, "head")
    end = None if obs.end is None else parse_ns(obs.end, "end")
    if obs.available_from is not None:
        parse_ns(obs.available_from, "availableFrom")
    if head < start:
        raise MediaTimelineInvalid("head precedes start")
    if end is not None and not start <= end <= head:
        raise MediaTimelineInvalid("end must lie between start and head")
    if obs.segment_duration is not None and not obs.segment_duration > 0:
        raise MediaTimelineInvalid("segmentDuration must be positive")
    if obs.report_interval is not None and not obs.report_interval > 0:
        raise MediaTimelineInvalid("reportInterval must be positive")
    if obs.stall_after_seconds is not None and not obs.stall_after_seconds > 0:
        raise MediaTimelineInvalid("stallAfterSeconds must be positive")
    if obs.window_seconds is not None and not (
        MIN_WINDOW_SECONDS <= obs.window_seconds <= MAX_WINDOW_SECONDS
    ):
        raise MediaTimelineInvalid(
            f"windowSeconds must be between {MIN_WINDOW_SECONDS} and {MAX_WINDOW_SECONDS}"
        )
    if obs.clock is not None:
        if obs.clock.get("kind") not in CLOCK_KINDS:
            raise MediaTimelineInvalid(f"clock.kind must be one of {sorted(CLOCK_KINDS)}")
        offset = obs.clock.get("offset_seconds")
        if offset is not None and not isinstance(offset, int | float):
            raise MediaTimelineInvalid("clock.offsetSeconds must be a number")
    return start, head, end


def merge_media_timeline(
    current: dict | None, observed: Observation, *, now_iso: str
) -> tuple[dict, bool]:
    """Return ``(timeline, changed)``: the stored timeline after ``observed``.

    ``current`` is the stored map (snake_case keys) or ``None``. The result is exactly
    what is stored (``end`` is ``None`` while open).

    Raises:
        MediaTimelineInvalid: the observation contradicts itself.
        MediaTimelineConflict: the observation would move the stored timeline back.
    """
    start, head, end = _validate(observed)

    if not current:
        merged = {
            "start": str(start),
            "head": str(head),
            "end": None if end is None else str(end),
            "head_updated_at": now_iso,
            "segment_duration": observed.segment_duration,
            "report_interval": observed.report_interval,
            "window_seconds": observed.window_seconds,
            "clock": _clock_shape(observed.clock),
            "stall_after_seconds": observed.stall_after_seconds,
            "window_cursor": None,
            "source_windowed": False,
            "available_from": _merged_available_from(
                None, observed.available_from, start=start, head=head, end=end
            ),
        }
        merged["announced_state"] = announced_state(merged, now_iso=now_iso)
        return merged, True

    cur_start = parse_ns(current["start"], "stored start")
    cur_head = parse_ns(current["head"], "stored head")
    cur_end = None if current.get("end") is None else parse_ns(current["end"], "stored end")

    if start > cur_start:
        raise MediaTimelineConflict(f"start {start} is later than the stored start {cur_start}")
    if head < cur_head:
        raise MediaTimelineConflict(f"head {head} is behind the stored head {cur_head}")
    if cur_end is not None:
        if end is None and head <= cur_end:
            raise MediaTimelineConflict(
                f"reopening needs head past the previous end {cur_end}; head is {head}"
            )
        if end is not None and end != cur_end and end <= cur_head:
            raise MediaTimelineConflict(
                f"the timeline is complete at {cur_end}; it ends elsewhere only at new media "
                f"past the stored head {cur_head}, not at {end}"
            )

    segment_duration = (
        observed.segment_duration
        if observed.segment_duration is not None
        else _float_or_none(current.get("segment_duration"))
    )
    report_interval = (
        observed.report_interval
        if observed.report_interval is not None
        else _float_or_none(current.get("report_interval"))
    )
    merged = {
        "start": str(start),
        "head": str(head),
        "end": None if end is None else str(end),
        "head_updated_at": now_iso if head > cur_head else str(current.get("head_updated_at")),
        "segment_duration": segment_duration,
        "report_interval": report_interval,
        "window_seconds": (
            observed.window_seconds
            if observed.window_seconds is not None
            else _int_or_none(current.get("window_seconds"))
        ),
        "clock": _clock_shape(
            observed.clock if observed.clock is not None else current.get("clock")
        ),
        "stall_after_seconds": (
            observed.stall_after_seconds
            if observed.stall_after_seconds is not None
            else _float_or_none(current.get("stall_after_seconds"))
        ),
        "window_cursor": _ns_or_none(current.get("window_cursor")),
        "source_windowed": bool(current.get("source_windowed", False)),
        "available_from": _merged_available_from(
            current.get("available_from"),
            observed.available_from,
            start=start,
            head=head,
            end=end,
        ),
    }
    # The state is read with THIS write's clock, so an observation that moves nothing
    # still turns ``open`` into ``stalled`` once the threshold has passed — and that is
    # a change, so the route writes and announces it.
    merged["announced_state"] = announced_state(merged, now_iso=now_iso)
    return merged, merged != stored_shape(current)


def _merged_available_from(
    stored: object, observed: str | None, *, start: int, head: int, end: int | None
) -> str | None:
    """``available_from`` after a write: only later, never past ``head`` (or ``end``).

    ``None`` while nothing was ever reported, so a timeline whose writer never sends it
    stores nothing new and its reads fall back to ``start``.
    """
    if stored is None and observed is None:
        return None
    value = start if stored is None else parse_ns(stored, "stored available_from")
    if observed is not None:
        value = max(value, parse_ns(observed, "availableFrom"))
    value = max(value, start)
    value = min(value, head if end is None else min(head, end))
    return str(value)


def _int_or_none(value: object) -> int | None:
    return None if value is None else int(value)  # type: ignore[arg-type]


def _ns_or_none(value: object) -> str | None:
    return None if value is None else str(value)


def _clock_shape(value: object) -> dict | None:
    if not isinstance(value, dict) or value.get("kind") not in CLOCK_KINDS:
        return None
    out: dict = {"kind": str(value["kind"])}
    offset = value.get("offset_seconds")
    if offset is not None:
        out["offset_seconds"] = float(offset)
    return out


def _float_or_none(value: object) -> float | None:
    return None if value is None else float(value)  # type: ignore[arg-type]


def stored_shape(current: dict) -> dict:
    """``current`` normalised the way :func:`merge_media_timeline` writes it."""
    return {
        "start": str(current.get("start")),
        "head": str(current.get("head")),
        "end": None if current.get("end") is None else str(current.get("end")),
        "head_updated_at": str(current.get("head_updated_at")),
        "segment_duration": _float_or_none(current.get("segment_duration")),
        "report_interval": _float_or_none(current.get("report_interval")),
        "window_seconds": _int_or_none(current.get("window_seconds")),
        "clock": _clock_shape(current.get("clock")),
        "stall_after_seconds": _float_or_none(current.get("stall_after_seconds")),
        "window_cursor": _ns_or_none(current.get("window_cursor")),
        "source_windowed": bool(current.get("source_windowed", False)),
        "available_from": _ns_or_none(current.get("available_from")),
        # A timeline written before announcements were stored reads as having announced
        # its write-driven state, which is what it did announce.
        "announced_state": str(current.get("announced_state") or timeline_state(current)),
    }


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def stall_after_seconds(
    segment_duration: float | None,
    report_interval: float | None = None,
    configured: float | None = None,
) -> float:
    """The writer's ``configured`` threshold, else
    ``max(60 s, 3 x segment_duration, 2 x report_interval)``."""
    if configured:
        return float(configured)
    threshold = MIN_STALL_SECONDS
    if segment_duration:
        threshold = max(threshold, STALL_SEGMENTS * float(segment_duration))
    if report_interval:
        threshold = max(threshold, STALL_REPORTS * float(report_interval))
    return threshold


def liveness(timeline: dict, *, now_iso: str) -> str:
    """``complete`` | ``stalled`` | ``live``, derived from the stored facts."""
    if timeline.get("end") is not None:
        return COMPLETE
    updated = timeline.get("head_updated_at")
    if not updated:
        return STALLED
    age = (_parse_iso(now_iso) - _parse_iso(str(updated))).total_seconds()
    threshold = stall_after_seconds(
        _float_or_none(timeline.get("segment_duration")),
        _float_or_none(timeline.get("report_interval")),
        _float_or_none(timeline.get("stall_after_seconds")),
    )
    return STALLED if age > threshold else LIVE


def announced_state(timeline: dict, *, now_iso: str) -> str:
    """``open`` | ``stalled`` | ``complete``: :func:`liveness` in the vocabulary a
    write announces (``AssetMediaTimelineChanged.state``)."""
    reading = liveness(timeline, now_iso=now_iso)
    return OPEN if reading == LIVE else reading


def timeline_wire(timeline: dict | None, *, now_iso: str) -> dict | None:
    """The ``mediaTimeline`` an asset read exposes, or ``None`` when it has none.

    camelCase keys, ``end`` present (``None`` while open), ns kept as strings.
    ``availableFrom`` is always present: the stored value, else ``start``.
    ``windowCursor`` is how far the source has been announced for analysis (the value a
    timeline write already answers), ``None`` before the first window is planned; the
    connector page's "Analysed up to" reads it.
    """
    if not timeline:
        return None
    shape = stored_shape(timeline)
    return {
        "start": shape["start"],
        "head": shape["head"],
        "end": shape["end"],
        "headUpdatedAt": shape["head_updated_at"],
        "availableFrom": shape["available_from"] or shape["start"],
        "segmentDuration": shape["segment_duration"],
        "windowSeconds": shape["window_seconds"] or DEFAULT_WINDOW_SECONDS,
        "clock": _clock_wire(shape["clock"]),
        "windowCursor": shape["window_cursor"],
        "liveness": liveness(timeline, now_iso=now_iso),
    }


def _clock_wire(clock: dict | None) -> dict | None:
    if not clock:
        return None
    out: dict = {"kind": clock["kind"]}
    if clock.get("offset_seconds") is not None:
        out["offsetSeconds"] = clock["offset_seconds"]
    return out


def live_source_fields(core: dict, *, now_iso: str) -> dict:
    """The live-source fields an asset read adds: ``mediaTimeline``, ``sourceRef`` and,
    for a derived asset, ``sourceAssetId`` + ``derivation`` (``domain.derivation``).

    Empty for an asset that has none, so every other asset's read is unchanged.
    """
    out: dict = {}
    wire = timeline_wire(core.get("media_timeline"), now_iso=now_iso)
    if wire is not None:
        out["mediaTimeline"] = wire
    if core.get("source_ref"):
        out["sourceRef"] = str(core["source_ref"])
    if core.get("source_asset_id"):
        out["sourceAssetId"] = str(core["source_asset_id"])
        record = core.get("derivation") if isinstance(core.get("derivation"), dict) else {}
        out["derivation"] = {
            "ruleId": record.get("rule_id"),
            "method": record.get("method"),
            "range": {"start": record.get("start"), "end": record.get("end")},
            **({"label": record["label"]} if record.get("label") else {}),
            **({"entryId": record["entry_id"]} if record.get("entry_id") else {}),
        }
    return out


#: The timeline's write-driven state: ``open`` until ``end`` is set, then ``complete``.
OPEN = "open"


def timeline_state(timeline: dict | None) -> str | None:
    """``open`` | ``complete``, or ``None`` without a timeline.

    Unlike :func:`liveness` this is a pure function of what was written, so it is the
    state a projection may store: it changes only on a write that also announces it
    (``AssetMediaTimelineChanged``). ``stalled`` depends on the clock, so a stored copy
    of it would be wrong a minute later.
    """
    if not timeline:
        return None
    return COMPLETE if timeline.get("end") is not None else OPEN


def search_projection(timeline: dict | None) -> dict | None:
    """The ``media_timeline`` the search document carries, or ``None``.

    ``liveness`` is ``live`` while open and ``complete`` once ended — never ``stalled``,
    which only a read with the clock can tell (:func:`liveness`). The document is
    re-projected on each open / complete change, not on head advances, so ``head`` here
    is the head at that change.
    """
    state = timeline_state(timeline)
    if state is None:
        return None
    shape = stored_shape(timeline)  # type: ignore[arg-type]
    return {
        "start": shape["start"],
        "head": shape["head"],
        "end": shape["end"],
        "segment_duration": shape["segment_duration"],
        "liveness": COMPLETE if state == COMPLETE else LIVE,
    }


__all__ = [
    "CLOCK_KINDS",
    "announced_state",
    "COMPLETE",
    "DEFAULT_WINDOW_SECONDS",
    "MAX_WINDOW_SECONDS",
    "MIN_WINDOW_SECONDS",
    "LIVE",
    "MEDIA_TIMELINE_CONFLICT",
    "NS_PATTERN",
    "OPEN",
    "STALLED",
    "MediaTimelineConflict",
    "MediaTimelineInvalid",
    "Observation",
    "live_source_fields",
    "liveness",
    "merge_media_timeline",
    "parse_ns",
    "search_projection",
    "stall_after_seconds",
    "stored_shape",
    "timeline_state",
    "timeline_wire",
]
