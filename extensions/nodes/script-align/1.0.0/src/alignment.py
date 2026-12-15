"""Place a screenplay's scenes on a cut's timeline from what is said in them.

The cut's ``audio.transcript`` lane says what was said and when; the screenplay says what
each scene's characters say. A scene is wherever its dialogue is.

**Unique anchors, not a global alignment.** A Needleman–Wunsch pass over a feature
script and its transcript is on the order of 10^8 cells, and worse, it forces SCRIPT
order onto a cut — and editors move scenes. Instead:

1. an *anchor* is a run of ``n`` words that occurs exactly once in the transcript AND
   exactly once in the whole script, so it pins one scene to one moment without any
   assumption about order. Rarer phrasing anchors; "I don't know" never does;
2. a scene's anchors are grouped in time — an editor moves a scene, rarely scatters one —
   and the densest group wins, so one stray match elsewhere in the cut cannot stretch it;
3. the scene spans from the transcript row its first anchor falls in to the row its last
   one does, and its boundaries snap to the nearest shot cut within a tolerance, so it
   starts on a picture edit rather than mid-shot;
4. scenes that overlap after that are split where they meet.

A scene with too little distinctive dialogue (a silent scene, a montage, a two-line
exchange of stock phrases) is left UNALIGNED and reported, never placed by guesswork.

**The picture fills the gaps.** When a picture pass ran (``fill_from_picture``:
TwelveLabs Pegasus scenes from ``screenplay-scene-segments``), each run of unplaced scenes
sits in a gap its placed neighbours bound, and the picture's scenes inside that gap are
assigned to them in script order by agreement on interior/exterior, light and setting. A
picture placement is a different kind of claim from a dialogue one — it says "a scene that
looks like this is between those two" — so it says so (``method``) and its confidence is
capped. It then snaps and splits like every other placement.

Pure: rows in, placements out. Reading lanes and writing the result is the handler's job.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

#: Words in an anchor. Four is distinctive in natural dialogue without being so long
#: that one transcription slip (a dropped "the") destroys every anchor in a line.
DEFAULT_NGRAM = 4

#: A shorter second pass for scenes the first one could not place: short speeches carry
#: few four-word runs, and a unique three-word run is still a strong pin.
FALLBACK_NGRAM = 3

#: A scene needs at least this many anchors in one group to be placed.
DEFAULT_MIN_ANCHORS = 2

#: Anchors further apart than this belong to different groups. Generous, because long
#: scenes with long silences are ordinary; the densest group still wins.
DEFAULT_MAX_GAP_MS = 120_000

#: How far a boundary may move to land on a cut.
DEFAULT_SNAP_TOLERANCE_MS = 1_500

#: How a placement was made — the scene lane's ``placementMethod``.
DIALOGUE = "dialogue"
VISION = "vision"

#: A picture placement's confidence never exceeds this. Its neighbours were placed on
#: evidence; it was placed by agreement inside a bounded gap, and a reviewer filters on the
#: difference.
VISION_CONFIDENCE_CAP = 0.5

#: How far a picture scene's summary may run on a lane row.
_MAX_SUMMARY_CHARS = 500

_APOSTROPHE = re.compile(r"(?<=\w)['’](?=\w)")
_WORD = re.compile(r"[^\W_]+")


def normalise(text: str) -> list[str]:
    """Comparable words: lower case, punctuation gone, ``don't`` and ``dont`` alike."""
    return _WORD.findall(_APOSTROPHE.sub("", text.lower()))


@dataclass(frozen=True)
class TranscriptRow:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class ScriptScene:
    """What the alignment needs of a scene: its identity, its spoken words in order, and —
    for the picture pass to agree with — the parts of its heading."""

    key: str
    lines: tuple[str, ...]
    #: Everything between INT/EXT and the time of day (``LANTERN HOUSE - KITCHEN``).
    setting: str | None = None
    int_ext: str | None = None
    time_of_day: str | None = None


@dataclass(frozen=True)
class VisionSegment:
    """One scene a picture pass saw: a span of the cut and what it looked like."""

    start_ms: int
    end_ms: int
    place: str | None = None
    int_ext: str | None = None
    time_of_day: str | None = None
    summary: str | None = None
    confidence: float | None = None

    @property
    def midpoint_ms(self) -> float:
        return (self.start_ms + self.end_ms) / 2


@dataclass
class Placement:
    """Where one scene landed, or why it did not."""

    key: str
    start_ms: int | None = None
    end_ms: int | None = None
    anchors: int = 0
    words: int = 0
    covered_words: int = 0
    reason: str | None = None
    method: str = DIALOGUE
    #: A picture placement's own confidence (already capped); unused for dialogue.
    vision_confidence: float | None = None
    #: What the picture pass said happens in the scene (picture placements only).
    summary: str | None = None

    @property
    def placed(self) -> bool:
        return self.start_ms is not None and self.end_ms is not None

    @property
    def confidence(self) -> float:
        """Share of the scene's spoken words its winning anchors cover — or, for a picture
        placement, the picture pass's confidence, never above ``VISION_CONFIDENCE_CAP``."""
        if self.method == VISION:
            return self.vision_confidence or 0.0
        return round(self.covered_words / self.words, 3) if self.words else 0.0


@dataclass(frozen=True)
class _Token:
    word: str
    row: int
    start_ms: int
    end_ms: int


@dataclass
class _Anchor:
    scene_word: int
    transcript_token: int
    size: int


@dataclass
class _SceneWords:
    scene: ScriptScene
    words: list[str] = field(default_factory=list)
    anchors: list[_Anchor] = field(default_factory=list)


def transcript_tokens(rows: list[TranscriptRow]) -> list[_Token]:
    """Every transcript word with a time — spread evenly across its row.

    A row is a line of speech; nothing finer is known about where in it each word falls,
    and an even spread is the honest estimate. It only matters inside a row, and a scene
    boundary is taken from the row, not from the word.
    """
    tokens: list[_Token] = []
    for index, row in enumerate(rows):
        words = normalise(row.text)
        span = max(row.end_ms - row.start_ms, 1)
        for position, word in enumerate(words):
            start = row.start_ms + span * position // len(words)
            end = row.start_ms + span * (position + 1) // len(words)
            tokens.append(_Token(word, index, start, end))
    return tokens


def _grams(words: list[str], size: int) -> list[tuple[str, ...]]:
    return [tuple(words[i : i + size]) for i in range(len(words) - size + 1)]


def align(
    scenes: list[ScriptScene],
    rows: list[TranscriptRow],
    *,
    ngram: int = DEFAULT_NGRAM,
    min_anchors: int = DEFAULT_MIN_ANCHORS,
    max_gap_ms: int = DEFAULT_MAX_GAP_MS,
) -> list[Placement]:
    """Place every scene on the transcript's timeline, in script order."""
    ordered = sorted(rows, key=lambda r: (r.start_ms, r.end_ms))
    tokens = transcript_tokens(ordered)
    words = [t.word for t in tokens]
    script = [
        _SceneWords(scene, [w for line in scene.lines for w in normalise(line)]) for scene in scenes
    ]

    sizes = [ngram] + ([FALLBACK_NGRAM] if ngram > FALLBACK_NGRAM else [])
    for size in sizes:
        pending = [s for s in script if len(s.anchors) < min_anchors]
        if not pending:
            break
        transcript_counts = Counter(_grams(words, size))
        transcript_at = {
            gram: index
            for index, gram in enumerate(_grams(words, size))
            if transcript_counts[gram] == 1
        }
        script_counts = Counter(gram for s in script for gram in _grams(s.words, size))
        for scene_words in pending:
            for position, gram in enumerate(_grams(scene_words.words, size)):
                if script_counts[gram] == 1 and gram in transcript_at:
                    scene_words.anchors.append(_Anchor(position, transcript_at[gram], size))

    return [
        _place(scene_words, tokens, ordered, min_anchors=min_anchors, max_gap_ms=max_gap_ms)
        for scene_words in script
    ]


def _place(
    scene_words: _SceneWords,
    tokens: list[_Token],
    rows: list[TranscriptRow],
    *,
    min_anchors: int,
    max_gap_ms: int,
) -> Placement:
    placement = Placement(key=scene_words.scene.key, words=len(scene_words.words))
    if not scene_words.words:
        placement.reason = "the scene has no dialogue"
        return placement
    anchors = sorted(scene_words.anchors, key=lambda a: a.transcript_token)
    groups: list[list[_Anchor]] = []
    for anchor in anchors:
        if groups and (
            tokens[anchor.transcript_token].start_ms
            - tokens[groups[-1][-1].transcript_token].start_ms
            <= max_gap_ms
        ):
            groups[-1].append(anchor)
        else:
            groups.append([anchor])
    best = max(groups, key=lambda g: (len(g), -g[0].transcript_token), default=[])
    if len(best) < min_anchors:
        placement.anchors = len(best)
        placement.reason = (
            f"{len(best)} distinctive phrase(s) matched the transcript; "
            f"{min_anchors} are needed to place a scene"
        )
        return placement
    first = tokens[best[0].transcript_token]
    last = tokens[best[-1].transcript_token + best[-1].size - 1]
    covered = {a.scene_word + offset for a in best for offset in range(a.size)}
    placement.start_ms = rows[first.row].start_ms
    placement.end_ms = rows[last.row].end_ms
    placement.anchors = len(best)
    placement.covered_words = len(covered)
    return placement


# ---------------------------------------------------------------------------
# The picture pass: placing what the dialogue could not
# ---------------------------------------------------------------------------

#: What one picture scene is worth to a script scene. Every segment inside a gap is
#: plausibly one of its scenes (``_BASE``); agreement on what a heading states adds, a
#: contradiction subtracts, so a scene the picture contradicts is left unplaced rather
#: than forced into the gap.
_BASE = 0.25
_INT_EXT_AGREES = 1.0
_INT_EXT_COMPATIBLE = 0.5
_INT_EXT_CONTRADICTS = -1.0
_LIGHT_AGREES = 0.5
_LIGHT_CONTRADICTS = -0.5
_PLACE_WEIGHT = 1.0
#: Placing one more scene breaks a tie in favour of placing it: two silent scenes and
#: two segments that say nothing are one segment each, not both segments for the first.
_PLACED_BONUS = 0.1

#: INT/EXT pairs that are not the same value but do not contradict each other: a scene
#: that moves between inside and outside looks like either, and an establishing shot is
#: an exterior.
_COMPATIBLE_INT_EXT = frozenset(
    {
        frozenset({"INT-EXT", "INT"}),
        frozenset({"INT-EXT", "EXT"}),
        frozenset({"EST", "EXT"}),
    }
)

#: A heading's time of day → the light a picture of it shows (the prompt's four values).
#: ``CONTINUOUS`` and ``LATER`` name no light, so they agree and disagree with nothing.
_LIGHT_OF: dict[str, frozenset[str]] = {
    "DAY": frozenset({"DAY"}),
    "MORNING": frozenset({"DAY", "DAWN"}),
    "NIGHT": frozenset({"NIGHT"}),
    "EVENING": frozenset({"DUSK", "NIGHT"}),
    "DAWN": frozenset({"DAWN"}),
    "DUSK": frozenset({"DUSK"}),
}


def _score(scene: ScriptScene, segment: VisionSegment) -> float:
    """How much one picture scene looks like one script scene."""
    score = _BASE
    if scene.int_ext and segment.int_ext:
        if scene.int_ext == segment.int_ext:
            score += _INT_EXT_AGREES
        elif frozenset({scene.int_ext, segment.int_ext}) in _COMPATIBLE_INT_EXT:
            score += _INT_EXT_COMPATIBLE
        else:
            score += _INT_EXT_CONTRADICTS
    light = _LIGHT_OF.get(scene.time_of_day or "")
    if light and segment.time_of_day:
        score += _LIGHT_AGREES if segment.time_of_day in light else _LIGHT_CONTRADICTS
    setting, place = set(normalise(scene.setting or "")), set(normalise(segment.place or ""))
    if setting and place:
        score += _PLACE_WEIGHT * len(setting & place) / len(setting | place)
    return score


def _assign(
    scenes: list[ScriptScene], segments: list[VisionSegment], groups: list[int]
) -> list[tuple[int, int, int]]:
    """The best monotone assignment of time-ordered segments to script-ordered scenes.

    Each scene takes a contiguous run of segments or none; a segment belongs to one scene
    or none; runs follow script order; a run never spans two ``groups`` (the free stretches
    a placed scene separates — taking both would swallow the placed scene). Exhaustive over
    that space (a dynamic programme, ``O(scenes × segments²)``: a gap holds a handful of
    each). Returns ``(scene index, first segment, last segment)`` per placed scene.
    """
    n, m = len(scenes), len(segments)
    prefix = [[0.0] * (m + 1) for _ in range(n)]
    for i, scene in enumerate(scenes):
        for j, segment in enumerate(segments):
            prefix[i][j + 1] = prefix[i][j] + _score(scene, segment)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    choice: list[list[tuple[str, int]]] = [[("skip-scene", 0)] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(m + 1):
            best[i][j], choice[i][j] = best[i - 1][j], ("skip-scene", 0)
            if j and best[i][j - 1] > best[i][j]:
                best[i][j], choice[i][j] = best[i][j - 1], ("skip-segment", 0)
            for start in range(j):
                if groups[start] != groups[j - 1]:
                    continue
                gain = prefix[i - 1][j] - prefix[i - 1][start]
                if gain <= 0:
                    continue
                total = best[i - 1][start] + gain + _PLACED_BONUS
                if total > best[i][j] + 1e-9:
                    best[i][j], choice[i][j] = total, ("take", start)
    assignment: list[tuple[int, int, int]] = []
    i, j = n, m
    while i > 0:
        kind, start = choice[i][j]
        if kind == "take":
            assignment.append((i - 1, start, j - 1))
            i, j = i - 1, start
        elif kind == "skip-segment":
            j -= 1
        else:
            i -= 1
    return list(reversed(assignment))


def fill_from_picture(
    placements: list[Placement],
    scenes: list[ScriptScene],
    segments: list[VisionSegment],
) -> None:
    """Place the unplaced scenes inside the gaps their placed neighbours bound. In place.

    ``placements`` and ``scenes`` are in SCRIPT order, as :func:`align` returns them; run
    it before :func:`finalise`. A *gap* is a run of consecutive unplaced scenes, between
    the end of the placed scene before it and the start of the placed scene after it (the
    cut's start, and the end of the last picture scene, at the edges). Within it:

    * the picture scenes whose MIDPOINT falls inside the gap — and outside every span the
      dialogue placed, since an editor may have moved another scene into it — are the
      candidates, clipped to the free stretch they fall in. One that lies mostly over a
      placed scene is that scene's silent head or tail, not a scene of the gap's;
    * they are assigned to the gap's scenes in script order (:func:`_assign`), each scene a
      contiguous run of them inside one free stretch, by agreement on interior/exterior,
      light and setting. A picture placement therefore never overlaps a dialogue one;
    * a scene the picture does not single out stays unplaced, with its reason extended. A
      gap with no candidate at all is covered by its neighbours' own scenes in the
      picture, which is evidence the scene is not there, so nothing is guessed into it.

    A gap whose bounds cross — the edit put its neighbours in a different order from the
    script — is left alone: script order cannot say what lies between them.
    """
    ordered = sorted(
        (s for s in segments if s.end_ms > s.start_ms), key=lambda s: (s.start_ms, s.end_ms)
    )
    if not ordered:
        for placement in placements:
            if not placement.placed:
                placement.reason = _extended(placement.reason, "the picture pass saw no scenes")
        return
    cut_end = max(s.end_ms for s in ordered)
    placed_spans = [(p.start_ms or 0, p.end_ms or 0) for p in placements if p.placed]
    index = 0
    while index < len(placements):
        if placements[index].placed:
            index += 1
            continue
        stop = index
        while stop < len(placements) and not placements[stop].placed:
            stop += 1
        lo = (placements[index - 1].end_ms or 0) if index > 0 else 0
        hi = (placements[stop].start_ms or 0) if stop < len(placements) else cut_end
        _fill_gap(placements[index:stop], scenes[index:stop], lo, hi, ordered, placed_spans)
        index = stop


def _free_stretches(lo: int, hi: int, placed: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """``[lo, hi)`` minus the spans already placed, as sorted, disjoint stretches."""
    stretches: list[tuple[int, int]] = []
    cursor = lo
    for start, end in sorted((max(s, lo), min(e, hi)) for s, e in placed if e > lo and s < hi):
        if start > cursor:
            stretches.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < hi:
        stretches.append((cursor, hi))
    return stretches


def _fill_gap(
    gap: list[Placement],
    scenes: list[ScriptScene],
    lo: int,
    hi: int,
    segments: list[VisionSegment],
    placed: list[tuple[int, int]],
) -> None:
    if hi <= lo:
        for placement in gap:
            placement.reason = _extended(
                placement.reason,
                "the scenes either side of it are cut in a different order, so no gap bounds it",
            )
        return
    stretches = _free_stretches(lo, hi, placed)
    inside: list[VisionSegment] = []
    groups: list[int] = []
    for segment in segments:
        group = next(
            (g for g, (a, b) in enumerate(stretches) if a <= segment.midpoint_ms < b), None
        )
        if group is None:
            continue
        a, b = stretches[group]
        inside.append(
            VisionSegment(
                start_ms=max(segment.start_ms, a),
                end_ms=min(segment.end_ms, b),
                place=segment.place,
                int_ext=segment.int_ext,
                time_of_day=segment.time_of_day,
                summary=segment.summary,
                confidence=segment.confidence,
            )
        )
        groups.append(group)
    taken = (
        {i: (first, last) for i, first, last in _assign(scenes, inside, groups)} if inside else {}
    )
    for i, placement in enumerate(gap):
        if i not in taken:
            placement.reason = _extended(
                placement.reason, "the picture pass shows no scene for it between its neighbours"
            )
            continue
        first, last = taken[i]
        run = inside[first : last + 1]
        confidences = [s.confidence for s in run if s.confidence is not None]
        picture_confidence = sum(confidences) / len(confidences) if confidences else 1.0
        summaries = list(dict.fromkeys(s.summary.strip() for s in run if (s.summary or "").strip()))
        placement.start_ms, placement.end_ms = run[0].start_ms, run[-1].end_ms
        placement.method = VISION
        placement.vision_confidence = round(min(VISION_CONFIDENCE_CAP, picture_confidence), 3)
        placement.summary = " ".join(summaries)[:_MAX_SUMMARY_CHARS].rstrip() or None
        placement.reason = None


def _extended(reason: str | None, why: str) -> str:
    return f"{reason}; {why}" if reason else why


def finalise(
    placements: list[Placement],
    cuts_ms: list[int],
    *,
    tolerance_ms: int = DEFAULT_SNAP_TOLERANCE_MS,
) -> None:
    """Split overlaps, snap boundaries to cuts, and refuse anything left with no length.

    In place. Overlaps are split at their midpoint first so snapping sees each scene's
    own boundaries; snapping can then re-introduce a sliver of overlap, which is clamped
    to the later scene's start.
    """
    placed = sorted((p for p in placements if p.placed), key=lambda p: (p.start_ms, p.end_ms))
    spans = [[p.start_ms or 0, p.end_ms or 0] for p in placed]
    for earlier, later in pairwise(spans):
        if earlier[1] > later[0]:
            earlier[1] = later[0] = (earlier[1] + later[0]) // 2
    cuts = sorted(set(cuts_ms))
    if cuts:
        for span in spans:
            span[0], span[1] = (
                _snap(span[0], cuts, tolerance_ms),
                _snap(span[1], cuts, tolerance_ms),
            )
    for earlier, later in pairwise(spans):
        earlier[1] = min(earlier[1], later[0])
    for placement, (start, end) in zip(placed, spans, strict=True):
        if end <= start:
            placement.start_ms = placement.end_ms = None
            placement.reason = "it shares its whole span with another scene"
        else:
            placement.start_ms, placement.end_ms = start, end


def _snap(value: int, cuts: list[int], tolerance_ms: int) -> int:
    nearest = min(cuts, key=lambda cut: abs(cut - value))
    return nearest if abs(nearest - value) <= tolerance_ms else value


def lane_row(placement: Placement, scene: dict[str, Any]) -> dict[str, Any]:
    """One ``structure.scenes`` row (scene-segment-schema 1.2.0) for a placed scene."""
    start, end = placement.start_ms or 0, placement.end_ms or 0
    payload: dict[str, Any] = {
        "label": scene.get("heading") or placement.key,
        "confidence": placement.confidence,
        "placementMethod": placement.method,
    }
    if placement.summary:
        payload["summary"] = placement.summary
    for field_name, key in (
        ("sceneNumber", "number"),
        ("intExt", "int_ext"),
        ("timeOfDay", "time_of_day"),
        ("narrativeSceneRef", "entity_id"),
    ):
        if scene.get(key):
            payload[field_name] = scene[key]
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1000},
            "duration": {"value": end - start, "rate": 1000},
        },
        "payload": payload,
    }
