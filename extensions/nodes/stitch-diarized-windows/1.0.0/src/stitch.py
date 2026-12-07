"""Deterministic stitching of per-window MOSS transcripts into one asset-wide document.

Pure functions over plain dicts/lists. No AWS, no middleware, no model, no I/O — this is the
part of the stitch worth testing exhaustively, and it stays runnable in a unit test with
hand-built window documents. ``handler.py`` does the fetching and the S3 write around it.

WHAT IT DOES

A long asset is transcribed in overlapping windows, each its own MOSS call with its native
local speaker labels (``S01``, ``S02`` …) that mean nothing across calls. This module:

* **Seam de-duplication.** For adjacent windows k and k+1 overlapping on ``[s, s+O]`` where
  ``s`` is window k+1's start, the cut is ``c = s + O/2``. A segment is kept by the window
  whose side of ``c`` its MIDPOINT falls on (left keeps midpoint ``< c``, right keeps ``>= c``).
  A segment is never split or shortened. Each seam reports how many segments it dropped from
  each side, text present on only one side (possible loss) and near-duplicate text kept on
  both sides (possible duplication).
* **Overlap speaker linking.** In each overlap both windows transcribed the same audio, so
  local speaker *i* (window k) and *j* (window k+1) co-occur for ``M[i][j]`` seconds. A pure
  Python Hungarian assignment on ``M`` proposes one-to-one pairs; a pair is accepted when it
  covers at least ``min_link_seconds`` AND at least ``min_link_fraction`` of EACH side's
  overlap speech. Accepted pairs are chained across all seams by union-find into asset-global
  speakers. Two natives of the SAME window are never merged — MOSS already says they are
  different people. An unlinked local speaker becomes its own global with a warning.

The single-window asset is the degenerate case: no seams, no linking, every native maps to a
``SPEAKER_xx`` by first appearance, ``link_method`` ``single_window``, ``speaker_scope asset``.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "StitchParams",
    "StitchError",
    "Segment",
    "stitch_windows",
    "normalise_text",
    "text_similarity",
    "hungarian_min_cost",
]


class StitchError(ValueError):
    """A window document cannot be stitched (malformed or inconsistent input)."""


@dataclass(frozen=True)
class StitchParams:
    """Tunables, defaulted to the pipeline template's values."""

    overlap_seconds: float = 120.0
    min_link_seconds: float = 3.0
    min_link_fraction: float = 0.5
    voiceprint_segments_per_speaker: int = 5
    voiceprint_min_segment_seconds: float = 1.5
    language_fallback: str = "en"

    def __post_init__(self) -> None:
        if self.overlap_seconds < 0:
            raise StitchError("overlap_seconds must be >= 0")
        if self.min_link_seconds < 0:
            raise StitchError("min_link_seconds must be >= 0")
        if not 0.0 <= self.min_link_fraction <= 1.0:
            raise StitchError("min_link_fraction must be in [0, 1]")
        if self.voiceprint_segments_per_speaker < 1:
            raise StitchError("voiceprint_segments_per_speaker must be >= 1")
        if self.voiceprint_min_segment_seconds < 0:
            raise StitchError("voiceprint_min_segment_seconds must be >= 0")


@dataclass
class Segment:
    """One de-duplicated segment, carried through stitching before the output doc is built."""

    window_index: int
    native_speaker: str | None
    start: float
    end: float
    text: str

    @property
    def midpoint(self) -> float:
        return (self.start + self.end) / 2.0


# ---------------------------------------------------------------------------
# Text normalisation and similarity (seam duplicate detection)
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def normalise_text(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace — for duplicate comparison only.

    The stored segment text is never changed; this is purely how two overlap texts are
    compared so that "As I was saying," and "as i was saying" count as the same utterance.
    """
    lowered = _PUNCT.sub(" ", str(text).lower())
    return _WS.sub(" ", lowered).strip()


def text_similarity(a: str, b: str) -> float:
    """Jaccard similarity over normalised word sets, in ``[0, 1]``.

    A token-set measure rather than an edit distance: it is order-insensitive and dependency
    free, and two renderings of the same overlapped speech differ mostly by a word or two at
    the clipped edge. Empty on both sides is treated as identical (1.0); empty on one side 0.
    """
    sa = set(normalise_text(a).split())
    sb = set(normalise_text(b).split())
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


#: Two overlap texts at or above this normalised similarity are reported as a near-duplicate.
_DUPLICATE_SIMILARITY = 0.6


# ---------------------------------------------------------------------------
# Pure-Python Hungarian assignment (minimum cost, rectangular padded to square)
# ---------------------------------------------------------------------------


def hungarian_min_cost(cost: list[list[float]]) -> list[tuple[int, int]]:
    """Minimum-cost one-to-one assignment (Kuhn–Munkres) on a rectangular cost matrix.

    Returns the chosen ``(row, col)`` pairs for the real (unpadded) rows and columns only.
    Dependency-free: the overlap matrix is at most a handful of speakers per window, so an
    O(n³) dense implementation is more than fast enough and keeps the node pure-Python.

    Linking uses OVERLAP SECONDS (a benefit), so the caller negates to a cost before calling
    and interprets the result itself.
    """
    n_rows = len(cost)
    n_cols = len(cost[0]) if n_rows else 0
    if n_rows == 0 or n_cols == 0:
        return []
    size = max(n_rows, n_cols)
    big = 0.0
    for row in cost:
        for value in row:
            big = max(big, abs(value))
    big = big * size + 1.0
    # Square padded matrix; padding cells cost `big` so a real assignment is always preferred.
    matrix = [
        [cost[r][c] if r < n_rows and c < n_cols else big for c in range(size)] for r in range(size)
    ]

    # Munkres via potentials (O(n^3)). u/v are row/column potentials, p the matching.
    INF = float("inf")
    u = [0.0] * (size + 1)
    v = [0.0] * (size + 1)
    p = [0] * (size + 1)
    way = [0] * (size + 1)
    for i in range(1, size + 1):
        p[0] = i
        j0 = 0
        minv = [INF] * (size + 1)
        used = [False] * (size + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = INF
            j1 = -1
            for j in range(1, size + 1):
                if not used[j]:
                    cur = matrix[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(size + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    pairs: list[tuple[int, int]] = []
    for j in range(1, size + 1):
        r = p[j] - 1
        c = j - 1
        if r < n_rows and c < n_cols:
            pairs.append((r, c))
    return sorted(pairs)


# ---------------------------------------------------------------------------
# Union-find for chaining links across seams
# ---------------------------------------------------------------------------


class _UnionFind:
    def __init__(self) -> None:
        self._parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        self._parent.setdefault(x, x)
        root = x
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[x] != root:
            self._parent[x], x = root, self._parent[x]
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # Deterministic: the smaller key becomes the root so labelling is stable.
            lo, hi = sorted((ra, rb))
            self._parent[hi] = lo


# ---------------------------------------------------------------------------
# Window parsing
# ---------------------------------------------------------------------------


@dataclass
class _Window:
    """One window document, reduced to what stitching needs."""

    index: int
    segments: list[Segment]
    region: tuple[float, float] | None
    duration_seconds: float | None
    status: str
    incomplete_reason: str | None
    events: list[dict[str, Any]]


def _region_of(doc: dict[str, Any]) -> tuple[float, float] | None:
    """The window's decoded span on the asset timeline (``timeline.region``), if recorded."""
    timeline = doc.get("timeline") if isinstance(doc.get("timeline"), dict) else {}
    region = timeline.get("region") if isinstance(timeline, dict) else None
    if not isinstance(region, dict):
        return None
    start, end = region.get("start"), region.get("end")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end)):
        return None
    return float(start), float(end)


def _read_window(doc: Any, index: int) -> _Window:
    if not isinstance(doc, dict):
        raise StitchError(f"window {index}: document is not an object")
    duration = doc.get("duration_seconds")
    events = [
        {**event, "window_index": index}
        for event in (doc.get("events") or [])
        if isinstance(event, dict)
    ]
    return _Window(
        index=index,
        segments=_coerce_window(doc, index),
        region=_region_of(doc),
        duration_seconds=float(duration)
        if isinstance(duration, (int, float)) and not isinstance(duration, bool)
        else None,
        status=str(doc.get("status") or "complete"),
        incomplete_reason=doc.get("incomplete_reason"),
        events=events,
    )


def _coerce_window(doc: Any, index: int) -> list[Segment]:
    """Read one window's speech-transcript document into Segment rows in time order."""
    if not isinstance(doc, dict):
        raise StitchError(f"window {index}: document is not an object")
    segments = doc.get("segments")
    if not isinstance(segments, list):
        raise StitchError(f"window {index}: 'segments' is not an array")
    rows: list[Segment] = []
    for position, seg in enumerate(segments):
        if not isinstance(seg, dict):
            raise StitchError(f"window {index} segments[{position}] is not an object")
        start = seg.get("start")
        end = seg.get("end")
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            raise StitchError(f"window {index} segments[{position}]: start is not a number")
        if not isinstance(end, (int, float)) or isinstance(end, bool):
            raise StitchError(f"window {index} segments[{position}]: end is not a number")
        rows.append(
            Segment(
                window_index=index,
                native_speaker=seg.get("native_speaker") or seg.get("speaker_id"),
                start=float(start),
                end=float(end),
                text=str(seg.get("text") or ""),
            )
        )
    rows.sort(key=lambda s: (s.start, s.end))
    return rows


# ---------------------------------------------------------------------------
# Seam de-duplication
# ---------------------------------------------------------------------------


@dataclass
class _SeamReport:
    index: int
    overlap_start: float
    overlap_end: float
    cut: float
    dropped_left: int = 0
    dropped_right: int = 0
    single_sided_texts: list[str] = field(default_factory=list)
    duplicate_texts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "cut": self.cut,
            "dropped_left": self.dropped_left,
            "dropped_right": self.dropped_right,
            "single_sided_texts": self.single_sided_texts,
            "duplicate_texts": self.duplicate_texts,
        }


def _seam_bounds(left: _Window, right: _Window, params: StitchParams) -> tuple[float, float] | None:
    """The shared span ``[overlap_start, overlap_end]`` of two consecutive windows, or None.

    From the windows' recorded regions when both have one — the planner's actual extents,
    independent of where speech happens to fall. A window whose first speech starts after
    the overlap (silence there) must not move the cut into territory only it transcribed,
    which is what a segment-derived start would do. Regions that do not overlap (a failed
    window between them, or overlap 0) are NOT a seam: nothing was transcribed twice, so
    nothing may be dropped. Without regions, fall back to the right window's first segment
    plus the configured overlap.
    """
    if left.region is not None and right.region is not None:
        start, end = right.region[0], min(left.region[1], right.region[1])
        return (start, end) if end > start else None
    if not right.segments:
        return None
    start = min(seg.start for seg in right.segments)
    return start, start + params.overlap_seconds


def _dedupe_seams(
    windows: list[_Window], params: StitchParams
) -> tuple[list[Segment], list[_SeamReport], list[tuple[int, int, float, float]]]:
    """Keep each segment exactly once by the overlap-midpoint rule; report each seam.

    ``windows`` is ordered by window index. For consecutive windows that genuinely overlap
    on ``[a, b]`` the cut is ``c = (a + b) / 2``; the left window keeps segments with
    midpoint ``< c`` and the right keeps those ``>= c``. A segment is never split or
    shortened. Returns the kept segments, the seam reports and, per seam, the
    ``(left_pos, right_pos, overlap_start, overlap_end)`` that speaker linking uses.
    """
    kept: list[Segment] = []
    seams: list[_SeamReport] = []
    spans: list[tuple[int, int, float, float]] = []
    if not windows:
        return kept, seams, spans

    lowers = [float("-inf")] * len(windows)
    uppers = [float("inf")] * len(windows)
    for k in range(len(windows) - 1):
        bounds = _seam_bounds(windows[k], windows[k + 1], params)
        if bounds is None:
            continue
        overlap_start, overlap_end = bounds
        cut = (overlap_start + overlap_end) / 2.0
        uppers[k] = cut
        lowers[k + 1] = cut
        spans.append((k, k + 1, overlap_start, overlap_end))

        left_overlap = [
            seg for seg in windows[k].segments if overlap_start <= seg.midpoint <= overlap_end
        ]
        right_overlap = [
            seg for seg in windows[k + 1].segments if overlap_start <= seg.midpoint <= overlap_end
        ]
        report = _SeamReport(
            index=windows[k].index,
            overlap_start=round(overlap_start, 6),
            overlap_end=round(overlap_end, 6),
            cut=round(cut, 6),
            dropped_left=sum(1 for seg in left_overlap if seg.midpoint >= cut),
            dropped_right=sum(1 for seg in right_overlap if seg.midpoint < cut),
        )
        _annotate_seam_texts(report, left_overlap, right_overlap)
        seams.append(report)

    for k, window in enumerate(windows):
        for seg in window.segments:
            if lowers[k] <= seg.midpoint < uppers[k]:
                kept.append(seg)
    kept.sort(key=lambda s: (s.start, s.end))
    return kept, seams, spans


def _events_kept(windows: list[_Window], spans: list[tuple[int, int, float, float]]) -> list:
    """Window events, de-duplicated across seams by the same midpoint rule as segments."""
    lowers = [float("-inf")] * len(windows)
    uppers = [float("inf")] * len(windows)
    for left, right, start, end in spans:
        cut = (start + end) / 2.0
        uppers[left] = cut
        lowers[right] = cut
    kept: list[dict[str, Any]] = []
    for k, window in enumerate(windows):
        for event in window.events:
            start, end = event.get("start"), event.get("end")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                mid = (float(start) + float(end)) / 2.0
                if not lowers[k] <= mid < uppers[k]:
                    continue
            kept.append(event)
    kept.sort(key=lambda e: (e.get("start") is None, e.get("start") or 0.0))
    return kept


def _annotate_seam_texts(report: _SeamReport, left: list[Segment], right: list[Segment]) -> None:
    """Record single-sided and near-duplicate overlap texts for a seam (advisory)."""
    left_norm = [(seg, normalise_text(seg.text)) for seg in left if seg.text.strip()]
    right_norm = [(seg, normalise_text(seg.text)) for seg in right if seg.text.strip()]
    matched_right: set[int] = set()
    for lseg, lnorm in left_norm:
        best_j = -1
        best_sim = 0.0
        for j, (_, rnorm) in enumerate(right_norm):
            sim = text_similarity(lnorm, rnorm)
            if sim > best_sim:
                best_sim = sim
                best_j = j
        if best_sim >= _DUPLICATE_SIMILARITY:
            matched_right.add(best_j)
            report.duplicate_texts.append(lseg.text)
        else:
            report.single_sided_texts.append(lseg.text)
    for j, (rseg, _) in enumerate(right_norm):
        if j not in matched_right:
            report.single_sided_texts.append(rseg.text)


# ---------------------------------------------------------------------------
# Overlap speaker linking
# ---------------------------------------------------------------------------


def _link_overlap(
    windows: list[_Window],
    spans: list[tuple[int, int, float, float]],
    params: StitchParams,
) -> tuple[_UnionFind, list[dict[str, Any]]]:
    """Link native speakers across genuine seams by overlap co-occurrence.

    Returns the union-find over ``(window_index, native_speaker)`` keys — REAL window
    indices, so a failed window between two others never shifts a label — and the accepted
    links (``window_index``, ``native_speaker``, ``to_window``, ``to_native``, ``seconds``).
    Each seam is a one-to-one assignment between two adjacent windows, so a chain can never
    hold two natives of the same window.
    """
    uf = _UnionFind()
    links: list[dict[str, Any]] = []
    for left_pos, right_pos, overlap_start, overlap_end in spans:
        left_w, right_w = windows[left_pos], windows[right_pos]
        zone = (overlap_start, overlap_end)
        # Only speech inside the shared span counts, on both sides.
        left = [s for s in left_w.segments if _span_overlap(s, zone) > 0]
        right = [s for s in right_w.segments if _span_overlap(s, zone) > 0]
        left_speakers = _speakers_in(left)
        right_speakers = _speakers_in(right)
        if not left_speakers or not right_speakers:
            continue

        # Co-occurrence seconds M[i][j], clipped to the shared span.
        m = [[0.0 for _ in right_speakers] for _ in left_speakers]
        for i, li in enumerate(left_speakers):
            for lseg in (s for s in left if s.native_speaker == li):
                for j, rj in enumerate(right_speakers):
                    for rseg in (s for s in right if s.native_speaker == rj):
                        lo = max(lseg.start, rseg.start, overlap_start)
                        hi = min(lseg.end, rseg.end, overlap_end)
                        m[i][j] += max(0.0, hi - lo)
        left_total = {
            li: sum(_span_overlap(s, zone) for s in left if s.native_speaker == li)
            for li in left_speakers
        }
        right_total = {
            rj: sum(_span_overlap(s, zone) for s in right if s.native_speaker == rj)
            for rj in right_speakers
        }

        cost = [[-value for value in row] for row in m]
        for i, j in hungarian_min_cost(cost):
            seconds = m[i][j]
            li, rj = left_speakers[i], right_speakers[j]
            lt = left_total[li]
            rt = right_total[rj]
            if (
                seconds >= params.min_link_seconds
                and lt > 0
                and rt > 0
                and seconds >= params.min_link_fraction * lt
                and seconds >= params.min_link_fraction * rt
            ):
                uf.union((left_w.index, li), (right_w.index, rj))
                links.append(
                    {
                        "window_index": left_w.index,
                        "native_speaker": li,
                        "to_window": right_w.index,
                        "to_native": rj,
                        "seconds": round(seconds, 6),
                    }
                )
    return uf, links


def _span_overlap(seg: Segment, span: tuple[float, float]) -> float:
    lo = max(seg.start, span[0])
    hi = min(seg.end, span[1])
    return max(0.0, hi - lo)


def _speakers_in(window: list[Segment]) -> list[str]:
    """Distinct native speakers in a window, in first-appearance order (None excluded)."""
    seen: list[str] = []
    for seg in window:
        sp = seg.native_speaker
        if sp is not None and sp not in seen:
            seen.append(sp)
    return seen


# ---------------------------------------------------------------------------
# Top-level stitch
# ---------------------------------------------------------------------------


def _speaker_label(ordinal: int) -> str:
    return f"SPEAKER_{ordinal:02d}"


def stitch_windows(
    window_docs: list[dict[str, Any]],
    params: StitchParams,
    *,
    window_indices: list[int] | None = None,
    duration_seconds: float | None = None,
    language: str | None = None,
    representation_id: str | None = None,
) -> dict[str, Any]:
    """Stitch ordered per-window documents into one asset-wide ``speech-transcript.v1`` doc.

    ``window_docs`` MUST be in window order. ``window_indices`` are their REAL planner
    indices (default 0..n-1); when a window failed upstream they are not contiguous, and the
    gap is not a seam. Returns a dict with the canonical ``document`` (``speech-transcript.v1``,
    asset timeline) and the derived ``sentences``, ``voiceprint_utterances``, ``seams`` and
    ``warnings`` the node output (I4) exposes, plus ``speaker_scope`` / ``speaker_count`` /
    ``window_count``.
    """
    if not window_docs:
        raise StitchError("no window documents to stitch")
    indices = list(window_indices) if window_indices is not None else list(range(len(window_docs)))
    if len(indices) != len(window_docs) or indices != sorted(set(indices)):
        raise StitchError("window_indices must be strictly increasing, one per document")

    windows = [_read_window(doc, index) for index, doc in zip(indices, window_docs, strict=True)]
    kept, seam_reports, spans = _dedupe_seams(windows, params)

    warnings: list[dict[str, Any]] = []

    # A window that ran out of tokens or could not be parsed is part of the transcript, so
    # the stitched document inherits that it is incomplete — never silently complete.
    status = "complete"
    incomplete_reason: str | None = None
    for window in windows:
        if window.status != "complete":
            reason = window.incomplete_reason or "window_failed"
            warnings.append(
                {
                    "code": f"window_{window.status}",
                    "message": f"window {window.index} is {window.status} ({reason})",
                    "window_index": window.index,
                }
            )
            if incomplete_reason is None:
                status, incomplete_reason = "incomplete", reason

    # Link speakers across seams.
    single_window = len(windows) == 1
    if single_window:
        uf = _UnionFind()
        links: list[dict[str, Any]] = []
    else:
        uf, links = _link_overlap(windows, spans, params)

    # Every (window, native) key that actually appears in a KEPT segment.
    keys: list[tuple[int, str]] = []
    for seg in kept:
        if seg.native_speaker is not None:
            key = (seg.window_index, seg.native_speaker)
            if key not in keys:
                keys.append(key)

    # Group keys by union-find root, assign SPEAKER_xx by first appearance in kept order.
    root_to_label: dict[Any, str] = {}
    key_to_label: dict[tuple[int, str], str] = {}
    next_ordinal = 0
    for key in keys:
        root = uf.find(key)
        if root not in root_to_label:
            root_to_label[root] = _speaker_label(next_ordinal)
            next_ordinal += 1
        key_to_label[key] = root_to_label[root]

    # Determine each speaker's link method.
    members: dict[str, list[tuple[int, str]]] = {}
    for key, label in key_to_label.items():
        members.setdefault(label, []).append(key)

    linked_keys = {(link["window_index"], link["native_speaker"]) for link in links}
    linked_keys |= {(link["to_window"], link["to_native"]) for link in links}

    link_method: dict[str, str] = {}
    for label, member_keys in members.items():
        if single_window:
            link_method[label] = "single_window"
        elif len(member_keys) > 1 or any(k in linked_keys for k in member_keys):
            link_method[label] = "overlap"
        else:
            link_method[label] = "none"
            warnings.append(
                {
                    "code": "speaker_unlinked",
                    "message": (
                        f"{label} ({member_keys[0][1]} in window {member_keys[0][0]}) could "
                        "not be linked to another window by overlap co-occurrence"
                    ),
                    "window_index": member_keys[0][0],
                }
            )

    has_unlinked = any(method == "none" for method in link_method.values())
    speaker_scope = "window_partial" if has_unlinked else "asset"

    # Build the output speakers list, ordered by SPEAKER_xx ordinal. native_label/window_index
    # come from the FIRST member key in first-appearance order.
    speakers_out: list[dict[str, Any]] = []
    for label in sorted(members, key=lambda lab: int(lab.split("_")[1])):
        first_key = members[label][0]
        speakers_out.append(
            {
                "speaker_id": label,
                "native_label": first_key[1],
                "window_index": first_key[0],
                "identity_id": None,
                "link_method": link_method[label],
            }
        )

    # Build segments with global ids and asset-global speaker labels.
    segments_out: list[dict[str, Any]] = []
    activity_out: list[dict[str, Any]] = []
    for position, seg in enumerate(kept):
        if seg.native_speaker is None:
            speaker_id: str | None = None
            speaker_source: str | None = None
        else:
            speaker_id = key_to_label[(seg.window_index, seg.native_speaker)]
            speaker_source = "native_model" if single_window else "overlap_link"
        segments_out.append(
            {
                "segment_id": f"seg_{position:05d}",
                "start": seg.start,
                "end": seg.end,
                "text": seg.text,
                "speaker_id": speaker_id,
                "native_speaker": seg.native_speaker,
                "window_index": seg.window_index,
                "confidence": None,
                "timing_source": "native_model",
                "speaker_source": speaker_source,
                "words": None,
            }
        )
        activity_out.append({"start": seg.start, "end": seg.end, "speaker_id": speaker_id})

    # Duration: the caller's value if given, else the asset duration the windows report (each
    # container measures the whole derivative it read). The last kept segment end is only a
    # last resort: it understates by the trailing silence, and the duration is a reported fact.
    if duration_seconds is not None:
        duration = float(duration_seconds)
    else:
        reported = [w.duration_seconds for w in windows if w.duration_seconds is not None]
        duration = max(reported) if reported else max((seg.end for seg in kept), default=0.0)

    document = {
        "schema": "speech-transcript.v1",
        "status": status,
        "incomplete_reason": incomplete_reason,
        "candidate_id": "moss_native",
        "model_id": "moss-transcribe-diarize-0-9b",
        "language": language or params.language_fallback,
        "duration_seconds": duration,
        "capabilities": {
            "transcription": True,
            "segment_timestamps": True,
            "word_timestamps": False,
            "diarization": True,
        },
        "timeline": {
            "origin": "asset",
            "region": None,
            "source_time_base": None,
            "rendition": {
                "sample_rate": 16000,
                "channels": 1,
                "representation_id": representation_id,
            },
        },
        "speaker_scope": speaker_scope,
        "speakers": speakers_out,
        "segments": segments_out,
        "speaker_activity": activity_out,
        "events": _events_kept(windows, spans),
        "warnings": warnings,
        "seams": [report.to_dict() for report in seam_reports],
        "metrics": _empty_metrics(),
        "provenance": _empty_provenance(),
    }

    sentences = _sentences(segments_out)
    voiceprint_utterances = _voiceprint_utterances(kept, has_unlinked, params)

    return {
        "document": document,
        "sentences": sentences,
        "voiceprint_utterances": voiceprint_utterances,
        "seams": document["seams"],
        "warnings": warnings,
        "speaker_scope": speaker_scope,
        "speaker_count": len(speakers_out),
        "window_count": len(windows),
        "language": document["language"],
        "duration_seconds": duration,
        "links": links,
        "status": status,
        "incomplete_reason": incomplete_reason,
    }


def _sentences(segments_out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The build-diarization-output sentence shape: '' for an unattributed speaker."""
    rows = []
    for index, seg in enumerate(segments_out):
        rows.append(
            {
                "id": index,
                "text": seg["text"],
                "start": seg["start"],
                "end": seg["end"],
                "confidence": None,
                "speaker_id": seg["speaker_id"] or "",
            }
        )
    return rows


def _voiceprint_utterances(
    kept: list[Segment], has_unlinked: bool, params: StitchParams
) -> list[dict[str, Any]]:
    """When ANY speaker is unlinked, up to N longest eligible segments for EVERY
    (window, native) speaker so the voiceprint node can match unlinked locals against linked
    globals. Otherwise [] (nothing to resolve by voiceprint)."""
    if not has_unlinked:
        return []
    by_speaker: dict[tuple[int, str], list[Segment]] = {}
    for seg in kept:
        if seg.native_speaker is None:
            continue
        if (seg.end - seg.start) < params.voiceprint_min_segment_seconds:
            continue
        by_speaker.setdefault((seg.window_index, seg.native_speaker), []).append(seg)

    utterances: list[dict[str, Any]] = []
    for (window_index, native), segs in sorted(by_speaker.items()):
        longest = sorted(segs, key=lambda s: s.end - s.start, reverse=True)[
            : params.voiceprint_segments_per_speaker
        ]
        # Emit in time order with a stable per-speaker ordinal.
        for ordinal, seg in enumerate(sorted(longest, key=lambda s: (s.start, s.end))):
            utterances.append(
                {
                    "id": f"{window_index}:{native}:{ordinal}",
                    "start": seg.start,
                    "end": seg.end,
                    "window_index": window_index,
                    "native_speaker": native,
                }
            )
    return utterances


def _empty_metrics() -> dict[str, Any]:
    return {
        "model_load_seconds": None,
        "inference_seconds": None,
        "audio_seconds": None,
        "generated_tokens": None,
        "max_new_tokens": None,
        "peak_gpu_memory_bytes": None,
        "peak_host_memory_bytes": None,
        "gpu": None,
        "precision": None,
        "warm": None,
    }


def _empty_provenance() -> dict[str, Any]:
    return {
        "model_revision": None,
        "code_revision": None,
        "artifact_sha256": {},
        "image_version": None,
        "container_digest": None,
        "profile": "reference",
        "config_hash": None,
        "framework_versions": {
            "torch": None,
            "transformers": None,
            "cuda": None,
            "python": None,
        },
    }
