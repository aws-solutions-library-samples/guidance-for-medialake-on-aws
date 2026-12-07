"""The live-hour state documents and the pure helpers ``classify`` and ``prepare`` share.

1.1.0 adds the finalize backstop's rules: which stale index entries the hourly sweep
re-drives, removes or abandons (:func:`sweep_verdict`), and the attempt bounds.

1.3.0 adds the live stories helpers: the hour's
``origin_ns``, the ``open_stories`` prompt slot, and which sources of the
``open-story-sources`` index the sweep re-drives.

No I/O here: the handler reads the asset, the lane and the state, and these functions
decide. The document shapes (``live-hour/1``, ``live-hour-index/1``); the
reconcile step (``reconcile-live-partition``) writes the rest of ``hour``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

HOUR_SCHEMA = "live-hour/1"
INDEX_SCHEMA = "live-hour-index/1"
#: The eight reserved groups of the open-hours index. A constant of the node,
#: not ``settings.state.partitions``: the sweep reads exactly these eight documents.
INDEX_BUCKETS = 8
#: ``hour`` defaults when ``classify`` creates it; ``reconcile-live-partition`` owns them after.
DEFAULT_POLICY = {
    "settle_k": 2,
    "provisional": "on_close",
    "speakers": "window",
    "voice_persistence": "off",
}

# ---------------------------------------------------------------- start discrimination

#: ``origin.kind`` values that are an explicit start of this pipeline.
EXPLICIT_KINDS = frozenset({"spawned", "manual", "run-group", "rerun"})
WINDOW_EVENT = "AssetMetadataUpdated"
COMPLETE_EVENT = "AssetMediaTimelineChanged"


def start_case(origin: Any) -> str | None:
    """``sweep`` | ``explicit`` | ``window`` | ``complete`` for a run's origin, or ``None``.

    ``origin.kind`` first, then, for a service event only, the detail-type at the end of
    ``origin.triggeredBy`` (``{source}/{detail-type}``). The trigger worker does not record
    which trigger node fired, so this is the only discriminator there is.
    """
    origin = origin if isinstance(origin, dict) else {}
    kind = str(origin.get("kind") or "")
    if kind == "schedule":
        return "sweep"
    if kind in EXPLICIT_KINDS:
        return "explicit"
    if kind == "service-event":
        triggered_by = str(origin.get("triggeredBy") or "")
        if triggered_by.endswith("/" + WINDOW_EVENT):
            return "window"
        if triggered_by.endswith("/" + COMPLETE_EVENT):
            return "complete"
    return None


def subject_asset_id(data: dict[str, Any]) -> str:
    """The run's subject asset: ``subject.assetId``, ``assetId``, then ``params.asset_id``."""
    subject = data.get("subject") if isinstance(data.get("subject"), dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    for candidate in (subject.get("assetId"), data.get("assetId"), params.get("asset_id")):
        text = str(candidate or "").strip()
        if text and "{{" not in text:
            return text
    return ""


# ---------------------------------------------------------------- the asset


def ns(value: Any) -> int | None:
    """A nanosecond count as an int; ``None`` when absent or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def hour_end_ms(asset: dict[str, Any]) -> int | None:
    """The hour's length in ms: its timeline end, else its derivation range; ``None`` open."""
    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), dict) else {}
    start, end = ns(timeline.get("start")), ns(timeline.get("end"))
    if start is not None and end is not None and end > start:
        return (end - start) // 1_000_000
    return None


def nominal_hour_ms(asset: dict[str, Any]) -> int | None:
    """The derivation range's length in ms (the hour the cut covers), when the asset says."""
    derivation = asset.get("derivation") if isinstance(asset.get("derivation"), dict) else {}
    span = derivation.get("range") if isinstance(derivation.get("range"), dict) else {}
    start, end = ns(span.get("start")), ns(span.get("end"))
    if start is not None and end is not None and end > start:
        return (end - start) // 1_000_000
    return None


def liveness(asset: dict[str, Any]) -> str:
    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), dict) else {}
    return str(timeline.get("liveness") or "")


def is_derived_live_hour(asset: dict[str, Any]) -> bool:
    """A derived cut of a live source: a source asset id and a media timeline."""
    return bool(asset.get("sourceAssetId")) and isinstance(asset.get("mediaTimeline"), dict)


# ---------------------------------------------------------------- the lane's head

#: History outcomes whose range is committed (``await-lane-coverage`` 1.0.0's rule).
COMMITTED_OUTCOMES = frozenset({"production", "promoted"})


def _committed_ranges(items: list[dict[str, Any]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        outcome = item.get("outcome") or ("production" if item.get("kind") == "append" else None)
        span = item.get("range") if isinstance(item.get("range"), dict) else {}
        start, end = span.get("fromMs"), span.get("toMs")
        if outcome not in COMMITTED_OUTCOMES:
            continue
        if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in (start, end)):
            continue
        if end > start:
            out.append((int(start), int(end)))
    return out


def max_head_ms(items: list[dict[str, Any]]) -> int | None:
    """The largest committed ``range.toMs``: how far any window has reached."""
    ends = [end for _, end in _committed_ranges(items)]
    return max(ends) if ends else None


def contiguous_head_ms(items: list[dict[str, Any]], tolerance_ms: int) -> int:
    """The end of the gap-free committed prefix from the hour's start.

    The lane's own head moves forward only, past a window that has not committed yet: the
    live transcript pipeline runs windows concurrently, so window N+1 can commit before
    window N. Advancing to that head would mark N's time processed before its cues and
    frames exist, and reading N+1's rows would number windows in arrival order (a late N
    then shifts every later ``wNN`` label). Up to this head, every window that will ever
    commit has, so the rows read form a prefix and keep the whole-hour export's numbering.

    Ranges are joined when a gap between them is at most ``tolerance_ms``; the first one
    must start within ``tolerance_ms`` of the hour's start. A gap that never fills (a
    late window that turned out silent writes no version) holds the head until the hour
    finalizes, which reads the whole lane.
    """
    head = 0
    for start, end in sorted(_committed_ranges(items)):
        if start > head + tolerance_ms:
            break
        head = max(head, end)
    return head


# ---------------------------------------------------------------- documents


def new_hour(
    *,
    hour_asset_id: str,
    source_asset_id: str,
    end_ms: int | None,
    complete_seen: bool,
    now: str,
    origin_ns: int | None = None,
) -> dict[str, Any]:
    """The ``hour`` document ``classify`` creates on first sight (``expected_revision=0``).

    1.3.0: ``origin_ns``, the hour's start on the source's absolute timeline, when the
    asset says (:func:`origin_ns`); an hour without it takes no story parts.
    """
    body = {
        "schema": HOUR_SCHEMA,
        "hour_asset_id": hour_asset_id,
        "source_asset_id": source_asset_id,
        "indexed": True,
        "hour_end_ms": end_ms,
        "complete_seen": complete_seen,
        "status": "open",
        "finalize_attempts": 0,
        "closed_reason": None,
        "closing": None,
        "processed_until_ms": 0,
        "settled_until_ms": 0,
        "window_ordinal": 0,
        "segments": [],
        "next_seq": 1,
        "speakers": {},
        "mentions": {},
        "outbox": {"seq": 0, "pending": [], "failed": []},
        "shadow": {"reference_diff": None},
        "policy": dict(DEFAULT_POLICY),
        "voice": {"tags": {}, "stored": {}, "proposals": []},
        "opened_at": now,
    }
    if origin_ns is not None:
        body["origin_ns"] = int(origin_ns)
    return body


def origin_ns(asset: dict[str, Any]) -> int | None:
    """The hour's start in ns on the source's timeline: the
    derivation range's start, else the media timeline's start; ``None`` when neither."""
    derivation = asset.get("derivation") if isinstance(asset.get("derivation"), dict) else {}
    span = derivation.get("range") if isinstance(derivation.get("range"), dict) else {}
    start = ns(span.get("start"))
    if start is not None:
        return start
    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), dict) else {}
    return ns(timeline.get("start"))


def index_bucket(source_asset_id: str) -> int:
    """The first byte of SHA-256(source asset id), mod 8."""
    return hashlib.sha256(source_asset_id.encode("utf-8")).digest()[0] % INDEX_BUCKETS


def index_group(source_asset_id: str) -> str:
    """The reserved group (``_index-0`` … ``_index-7``) holding a source's open hours.

    An hour group is a Media Lake asset id, which never starts with ``_``, so these
    groups cannot collide with one.
    """
    return f"_index-{index_bucket(source_asset_id)}"


def add_index_entry(
    hour_asset_id: str, source_asset_id: str, now: str, no_change: Any
) -> Callable[[dict[str, Any] | None], Any]:
    """An ``update`` function adding one hour to its bucket; an existing entry is kept as is.

    Idempotent: re-applying it after a crash, or by a second run, changes nothing, so the
    entry keeps its first ``opened_at`` (rule 1).
    """

    def apply(current: dict[str, Any] | None) -> Any:
        body = dict(current or {"schema": INDEX_SCHEMA, "open": {}})
        entries = dict(body.get("open") or {})
        if hour_asset_id in entries:
            return no_change
        entries[hour_asset_id] = {"source_asset_id": source_asset_id, "opened_at": now}
        body["schema"] = INDEX_SCHEMA
        body["open"] = entries
        return body

    return apply


def remove_index_entry(hour_asset_id: str, no_change: Any) -> Callable[[dict | None], Any]:
    """An ``update`` function removing one hour from its bucket (absent: no change)."""
    return remove_index_entries([hour_asset_id], no_change)


def remove_post_close_entries(
    hour_asset_ids: list[str], no_change: Any
) -> Callable[[dict | None], Any]:
    """1.4.0: an ``update`` function removing hours from one bucket's ``post_close`` map."""
    gone = set(hour_asset_ids)

    def apply(current: dict[str, Any] | None) -> Any:
        later = dict((current or {}).get("post_close") or {})
        if not gone & set(later):
            return no_change
        for hour_asset_id in gone:
            later.pop(hour_asset_id, None)
        return {**(current or {}), "post_close": later}

    return apply


def remove_index_entries(hour_asset_ids: list[str], no_change: Any) -> Callable[[dict | None], Any]:
    """An ``update`` function removing several hours from one bucket (none present: no change)."""
    gone = set(hour_asset_ids)

    def apply(current: dict[str, Any] | None) -> Any:
        entries = dict((current or {}).get("open") or {})
        if not gone & set(entries):
            return no_change
        for hour_asset_id in gone:
            entries.pop(hour_asset_id, None)
        return {**(current or {}), "schema": INDEX_SCHEMA, "open": entries}

    return apply


# ---------------------------------------------------------------- finalize backstop

#: An index entry younger than this is never a sweep candidate: one hour plus the
#: 2,100 s single-flight hold budget. A complete hour cannot be both
#: complete and past its hold budget earlier.
SWEEP_MIN_OPEN_SECONDS = 5700
#: A complete hour whose ``hour`` was written within this long may still have a
#: finalize running or held behind single flight (the hold budget).
COMPLETE_STALE_SECONDS = 2100
#: ``classify`` routes ``close`` (``finalize_failed``) once this many finalize
#: attempts were counted, and the sweep stops selecting an hour at ``ABANDON_AFTER``.
FORCE_CLOSE_AFTER = 3
ABANDON_AFTER = 6
#: The most hours one sweep re-drives (``requeue-self``'s ``max_items``).
MAX_REDRIVE = 500


def parse_iso(value: Any) -> float | None:
    """An ISO 8601 timestamp (``Z`` or an offset) as epoch seconds; ``None`` if unreadable."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def age_seconds(written_at: Any, now: float) -> float:
    """Seconds since ``written_at``; an unreadable or missing time counts as long ago.

    The sweep and the stall rule act on old hours only, so a timestamp the store did
    not return must not hold an hour open for ever.
    """
    then = parse_iso(written_at)
    return float("inf") if then is None else max(0.0, now - then)


def sweep_verdict(
    *,
    hour: dict[str, Any] | None,
    asset: dict[str, Any] | None,
    hour_age_seconds: float,
    stall_close_seconds: int,
) -> str:
    """What the finalize sweep does with one stale index entry.

    ``remove`` (the entry is stale: the hour is final, its document is gone, or the
    asset is), ``abandoned`` (due, but ``finalize_attempts`` reached
    :data:`ABANDON_AFTER`), ``select`` (re-drive it) or ``keep`` (not due yet).
    """
    if hour is None or hour.get("status") == "final" or asset is None:
        return "remove"
    state = liveness(asset)
    due = (state == "complete" and hour_age_seconds > COMPLETE_STALE_SECONDS) or (
        state == "stalled" and hour_age_seconds > stall_close_seconds
    )
    if not due:
        return "keep"
    if int(hour.get("finalize_attempts") or 0) >= ABANDON_AFTER:
        return "abandoned"
    return "select"


# ---------------------------------------------------------------- the transcript


def fmt_hms(ms: int) -> str:
    """``hh:mm:ss.sss`` (always 12 characters within an hour), the prompt's cue time form."""
    ms = max(0, int(ms))
    seconds, millis = divmod(ms, 1000)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _rational_ms(value: Any) -> int | None:
    """An OTIO RationalTime ``{value, rate}`` (or a bare number of seconds) in ms."""
    if isinstance(value, dict):
        try:
            number = float(value.get("value"))
            rate = float(value.get("rate") or 1.0)
        except (TypeError, ValueError):
            return None
        return round(number / rate * 1000)
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value) * 1000)
    except (TypeError, ValueError):
        return None


def _row_bounds_ms(row: dict[str, Any]) -> tuple[int, int] | None:
    time_range = row.get("timeRange") or {}
    start = _rational_ms(time_range.get("start_time"))
    duration = _rational_ms(time_range.get("duration"))
    if start is not None and duration is not None:
        return start, start + duration
    try:
        return int(row["startMs"]), int(row["endMs"])
    except (KeyError, TypeError, ValueError):
        return None


def _dig(obj: Any, path: str) -> Any:
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _scope_key(row: dict[str, Any]) -> str | None:
    run_id = row.get("createdByRunId")
    if run_id:
        return f"run:{run_id}"
    chunk = row.get("chunk")
    return None if chunk is None else f"chunk:{chunk}"


def build_cues(
    rows: list[dict[str, Any]], *, text_field: str = "label", speaker_field: str = "speaker"
) -> list[dict[str, Any]]:
    """Lane rows to cues ``{start_ms, end_ms, speaker_id, text}``, in time order.

    The speaker label is prefixed with the ordinal of the run that wrote the row
    (``w03_spk_0``), exactly as ``export-segment-transcript`` 1.0.0 does with
    ``speakerScope: window``: one producer run is one window, and Transcribe numbers each
    job's speakers from ``spk_0``. Ordinals follow each run's first row in time order over
    the rows given, so the caller reads the hour from its start up to the contiguous head
    (:func:`contiguous_head_ms`) to keep them stable from one run to the next and equal to
    the whole-hour export's: a window that commits late can then only extend the rows read,
    never land between two windows already numbered.
    """
    timed: list[tuple[int, int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bounds = _row_bounds_ms(row)
        if bounds is None or bounds[0] < 0 or bounds[1] <= bounds[0]:
            continue
        text = str(_dig(row.get("payload") or {}, text_field) or "").strip()
        if not text:
            continue
        timed.append((bounds[0], bounds[1], row))
    timed.sort(key=lambda item: (item[0], item[1]))
    ordinals: dict[str, int] = {}
    for _, _, row in timed:
        key = _scope_key(row)
        if key is not None and key not in ordinals:
            ordinals[key] = len(ordinals) + 1
    width = max(2, len(str(len(ordinals))))
    cues: list[dict[str, Any]] = []
    for start, end, row in timed:
        payload = row.get("payload") or {}
        speaker = str(_dig(payload, speaker_field) or "").strip()
        key = _scope_key(row)
        if speaker and key is not None:
            speaker = f"w{ordinals[key]:0{width}d}_{speaker}"
        cues.append(
            {
                "start_ms": start,
                "end_ms": end,
                "speaker_id": speaker,
                "text": str(_dig(payload, text_field)).strip(),
            }
        )
    return cues


# ---------------------------------------------------------------- the tail


def tail_start_ms(hour: dict[str, Any]) -> int:
    """Where this run's partition starts.

    The start of the oldest open segment; else the start of the last settled segment
    (one settled segment of context); else the hour's start.
    """
    segments = [s for s in hour.get("segments") or [] if isinstance(s, dict)]
    open_starts = [int(s["start_ms"]) for s in segments if s.get("status") == "open"]
    if open_starts:
        return min(open_starts)
    settled = [s for s in segments if s.get("status") == "settled"]
    if settled:
        return int(max(settled, key=lambda s: int(s["start_ms"]))["start_ms"])
    return 0


def _oldest_open(hour: dict[str, Any]) -> dict[str, Any] | None:
    open_ = [
        s for s in hour.get("segments") or [] if isinstance(s, dict) and s.get("status") == "open"
    ]
    return min(open_, key=lambda s: int(s["start_ms"])) if open_ else None


def tail_cut_ms(
    hour: dict[str, Any],
    tail: list[dict[str, Any]],
    head_ms: int,
    processed_ms: int,
    max_tail_ms: int,
    visible_ms: int,
) -> int | None:
    """1.6.0: where a bounded tail starts, or ``None`` when the whole tail is read.

    Only the oldest open segment is ever cut, and only when it is long: the cut is the
    first cue at or after ``head - max_tail_ms``, but no later than the analysed range's
    start (``processed_ms``, so every new cue is read) or ``visible_ms`` before the
    segment's stored end (so the prompt sees it carry on), and at least ``visible_ms``
    after the segment's start. An open segment shorter than that is read whole: several
    open segments are short by construction (each settles after ``settle_k`` runs).
    """
    if max_tail_ms <= 0 or not tail:
        return None
    oldest = _oldest_open(hour)
    if oldest is None:
        return None
    start = int(oldest["start_ms"])
    end = int(oldest.get("end_ms") or start)
    want = min(int(head_ms) - max_tail_ms, end - visible_ms, int(processed_ms))
    if want <= start + visible_ms:
        return None
    first = next((int(c["start_ms"]) for c in tail if int(c["start_ms"]) >= want), None)
    if first is None or first <= start:
        return None
    return first


def anchor_context(hour: dict[str, Any], cut_ms: int) -> dict[str, Any]:
    """1.6.0: the part of the oldest open segment a bounded tail leaves out, as a
    ``settled_segments`` entry ending at the cut, so the prompt reads the cut tail as that
    segment carrying on. It has no story yet (an open segment is assigned when it settles).
    """
    oldest = _oldest_open(hour) or {}
    return {
        "start_time": fmt_hms(int(oldest.get("start_ms") or 0)),
        "end_time": fmt_hms(int(cut_ms)),
        "kind": oldest.get("kind"),
        "subject": oldest.get("subject"),
        "participants": [
            {"speaker_id": p.get("speaker_id"), "name": p.get("name")}
            for p in oldest.get("participants") or []
            if isinstance(p, dict)
        ],
        "story_key": None,
    }


def prompt_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cues the live prompt reads, each with an integer ``id`` (its position here)."""
    return [
        {
            "id": index,
            "start_time": fmt_hms(cue["start_ms"]),
            "end_time": fmt_hms(cue["end_ms"]),
            "speaker_id": cue["speaker_id"],
            "text": cue["text"],
        }
        for index, cue in enumerate(cues)
    ]


def frame_rows(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tail as flat rows (seconds) for ``extract-lower-third-frames`` to place targets on."""
    return [
        {
            "start": round(cue["start_ms"] / 1000.0, 3),
            "end": round(cue["end_ms"] / 1000.0, 3),
            "speaker_id": cue["speaker_id"],
        }
        for cue in cues
    ]


def settled_context(hour: dict[str, Any], start_ms: int, count: int) -> list[dict[str, Any]]:
    """The last ``count`` settled segments that start before ``start_ms`` or at it."""
    settled = [
        s
        for s in hour.get("segments") or []
        if isinstance(s, dict) and s.get("status") == "settled" and int(s["start_ms"]) <= start_ms
    ]
    settled.sort(key=lambda s: int(s["start_ms"]))
    return (
        [
            {
                "start_time": fmt_hms(int(s["start_ms"])),
                "end_time": fmt_hms(int(s["end_ms"])),
                "kind": s.get("kind"),
                "subject": s.get("subject"),
                "participants": [
                    {"speaker_id": p.get("speaker_id"), "name": p.get("name")}
                    for p in s.get("participants") or []
                    if isinstance(p, dict)
                ],
                # 1.3.0: the story the code assigned it (prompt 3.0.0), or null.
                "story_key": (s.get("story_assignment") or {}).get("key"),
            }
            for s in settled[-count:]
        ]
        if count > 0
        else []
    )


def hour_speakers(hour: dict[str, Any]) -> list[dict[str, Any]]:
    """The named speakers of the hour so far, for the prompt's ``hour_speakers`` slot."""
    out: list[dict[str, Any]] = []
    for speaker_id, record in sorted((hour.get("speakers") or {}).items()):
        if not isinstance(record, dict) or not record.get("name"):
            continue
        out.append(
            {
                "speaker_id": speaker_id,
                "name": record.get("name"),
                "role": record.get("role"),
                "affiliation": record.get("affiliation"),
            }
        )
    return out


def prior_readings(readings: dict[str, Any] | None, before_ms: int) -> list[dict[str, Any]]:
    """Stored frame readings older than ``before_ms``, in ``merge-onscreen-names``' frame shape.

    Every reader ignores readings at or past ``processed_until_ms``: a crash
    between the ``readings`` and ``hour`` writes leaves such entries, and the run that
    re-processes that range writes them again.
    """
    entries = (readings or {}).get("entries") or {}
    out: list[dict[str, Any]] = []
    for entry in entries.values():
        if not isinstance(entry, dict):
            continue
        try:
            t_ms = int(entry.get("t_ms"))
        except (TypeError, ValueError):
            continue
        if t_ms >= before_ms:
            continue
        out.append(
            {
                "time": round(t_ms / 1000.0, 3),
                "speaker_id": entry.get("local_speaker"),
                "analysis": entry.get("analysis") or {},
            }
        )
    out.sort(key=lambda f: (f["time"], str(f["speaker_id"])))
    return out


def as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 1.3.0 stories

#: ``reconcile-live-partition`` 1.5.0's stories document and the index of its sources.
STORIES_SCHEMA = "live-source-stories/1"
STORY_INDEX_SCHEMA = "live-story-sources/1"
#: defaults and bounds of the package variables (``live_story_*``).
DEFAULT_STORY_MAX_GAP_SECONDS = 1200
DEFAULT_STORY_IDLE_SECONDS = 1800
STORY_MAX_GAP_BOUNDS = (300, 7200)
STORY_IDLE_BOUNDS = (600, 14400)
#: A source with pending story actions is re-driven once its entry is this old.
STORY_PENDING_STALE_SECONDS = 900
#: The prompt sees at most this many open stories.
OPEN_STORIES_LIMIT = 8
NS_PER_S = 1_000_000_000
NS_PER_MS = 1_000_000


def _cut(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    head = value[:limit]
    space = head.rfind(" ")
    return (head[:space] if space > limit // 2 else head).rstrip()


def has_story_work(stories: dict[str, Any] | None) -> bool:
    """An open story or a pending story action: the stories-only run has work."""
    if not isinstance(stories, dict) or stories.get("schema") != STORIES_SCHEMA:
        return False
    if (stories.get("outbox") or {}).get("pending"):
        return True
    return any(
        isinstance(s, dict) and s.get("status") == "open"
        for s in (stories.get("stories") or {}).values()
    )


def _gap_ns(at_ns: int, story: dict[str, Any]) -> int | None:
    distances = [
        max(0, at_ns - int(p["end_ns"]), int(p["start_ns"]) - at_ns)
        for p in story.get("parts") or []
        if isinstance(p, dict) and p.get("start_ns") is not None and p.get("end_ns") is not None
    ]
    return min(distances) if distances else None


def open_stories(
    stories: dict[str, Any] | None,
    at_ns: int,
    max_gap_seconds: int,
    limit: int = OPEN_STORIES_LIMIT,
    hour_start_ns: int | None = None,
) -> list[dict[str, Any]]:
    """The prompt's ``open_stories`` slot.

    1.4.0: the look-back across the hour boundary. With ``hour_start_ns`` and a tail that
    starts within ``max_gap_seconds`` of it, a story whose last part ends within
    ``max_gap_seconds`` before the hour's start is offered too, so the previous hour's
    open stories reach the new hour's first partitions.

    Open stories of the source whose nearest part is within ``max_gap_seconds`` of
    ``at_ns`` (the tail's start on the source's timeline), newest last part first, at
    most ``limit``: ``{story_key, title, summary, key_people, key_organizations,
    key_locations, minutes_before_this_transcript}``, trimmed to the prompt's limits.
    """
    if not isinstance(stories, dict) or stories.get("schema") != STORIES_SCHEMA:
        return []
    out: list[tuple[int, dict[str, Any]]] = []
    for story in (stories.get("stories") or {}).values():
        if not isinstance(story, dict) or story.get("status") != "open":
            continue
        gap_limit = int(max_gap_seconds) * NS_PER_S
        distance = _gap_ns(at_ns, story)
        if (
            (distance is None or distance > gap_limit)
            and hour_start_ns is not None
            and 0 <= at_ns - int(hour_start_ns) <= gap_limit
        ):
            last_end = int(story.get("last_end_ns") or 0)
            if last_end and 0 <= int(hour_start_ns) - last_end <= gap_limit:
                distance = int(hour_start_ns) - last_end
        if distance is None or distance > gap_limit:
            continue
        ranked = sorted(
            (e for e in (story.get("key_entities") or {}).values() if isinstance(e, dict)),
            key=lambda e: (-int(e.get("parts") or 0), -int(e.get("last_ns") or 0)),
        )

        def names(kind: str, count: int, ranked: list[dict[str, Any]] = ranked) -> list[str]:
            picked = [
                _cut(e["name"], 200) for e in ranked if e.get("type") == kind and e.get("name")
            ]
            return picked[:count]

        last_end = int(story.get("last_end_ns") or 0)
        out.append(
            (
                last_end,
                {
                    "story_key": str(story.get("key") or ""),
                    "title": _cut(story.get("title"), 120),
                    "summary": _cut(story.get("summary"), 600),
                    "key_people": names("person", 6),
                    "key_organizations": names("organization", 6),
                    "key_locations": names("location", 4),
                    "minutes_before_this_transcript": max(0, round((at_ns - last_end) / 60e9)),
                },
            )
        )
    out.sort(key=lambda item: (-item[0], item[1]["story_key"]))
    return [entry for _end, entry in out[:limit]]


def story_source_due(entry: Any, now: float, idle_seconds: int) -> bool:
    """Whether the sweep re-drives a source of the ``open-story-sources`` index:
    an open story idle for ``idle_seconds`` of wall time, or pending story actions whose
    entry was last written :data:`STORY_PENDING_STALE_SECONDS` ago."""
    entry = entry if isinstance(entry, dict) else {}
    opened = int(entry.get("open") or 0)
    pending = int(entry.get("pending") or 0)
    if opened > 0 and age_seconds(entry.get("last_activity_at"), now) >= idle_seconds:
        return True
    return pending > 0 and age_seconds(entry.get("updated_at"), now) >= STORY_PENDING_STALE_SECONDS


def remove_story_sources(sources: list[str], no_change: Any) -> Callable[[dict | None], Any]:
    """An ``update`` function removing sources from one ``open-story-sources`` bucket."""
    gone = set(sources)

    def apply(current: dict[str, Any] | None) -> Any:
        entries = dict((current or {}).get("sources") or {})
        if not gone & set(entries):
            return no_change
        for source in gone:
            entries.pop(source, None)
        return {**(current or {}), "schema": STORY_INDEX_SCHEMA, "sources": entries}

    return apply
