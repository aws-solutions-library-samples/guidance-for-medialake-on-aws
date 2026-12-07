"""Face-pipeline algorithms and tuning constants.

Seven nodes share this: ``face-plan``, ``face-detect``, ``face-track``,
``face-cluster``, ``face-name``, ``face-suggest`` and ``face-resolve``. They cannot
import from each other — each is its own Lambda artifact — so the logic they share
lives in the middleware layer, where a change bumps the layer version rather than
seven node versions.

Everything here is **pure**: no AWS, no I/O, no clock. That is what makes the numbers
below testable, and the numbers are the point — they are measurements carried over
from a system that ran on real broadcast content, not preferences.

**The fairness finding, which must survive the port.** Absolute sharpness and
brightness windows were *removed* from the external stack after measurement on a
two-hour broadcast (7,327 faces): the sharpness floor rejected 86.8% of faces, and the
brightness ceiling rejected 47% — "including 98-100% of the LIGHTEST-lit people's
faces while passing 89% of a dark-skinned anchor's". So quality ranking here is
**relative within an asset** (:func:`rank_faces_by_quality`), which removes that
measured skin-tone-correlated rejection bias. The precise claim: one broadcast's
measurement supports removing the absolute gates; it does not establish that the
remaining ranking is neutral across populations and media conditions, and no such
claim is made here. Do not reintroduce an absolute quality gate on face crops — it is
a measured fairness liability, not a theoretical one.

**Two thresholds that were one.** ``SEARCH_ACCEPT_SIMILARITY`` (85.0) in the external
stack decided *"assign this identity, no human involved"* — measured in a system where
every vector in the collection got there by automatic unreviewed top-ten indexing.
That makes 85.0 a defensible answer to "is this match worth looking at" and an
unexamined one for "is this match safe to act on unattended", which is materially more
consequential: the result is a named person written onto content, feeding rollups and
erasure. So it is split — :data:`IDENTITY_REVIEW_FLOOR` keeps the measured 85.0, and
:data:`IDENTITY_AUTO_ACCEPT` (99.0) is new, set from consequential-match guidance
rather than carried over.

"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "COHESION_ORDERS",
    "COHESION_ORDER_OBSERVED",
    "COHESION_ORDER_SHARED_NEIGHBOURS",
    "CROP_SECONDARY_FACE_AREA_RATIO",
    "DEFAULT_FRAME_INTERVAL_SEC",
    "GRID_MAX_CELLS",
    "GRID_TRUNCATION_WATERMARK",
    "IDENTITY_AUTO_ACCEPT",
    "IDENTITY_AUTO_ACCEPT_FLOOR",
    "IDENTITY_REVIEW_FLOOR",
    "MAX_FRAME_INTERVAL_SEC",
    "MIN_APPEARANCES",
    "MIN_FRAME_INTERVAL_SEC",
    "NAME_VOTE_INSTANT_SCORE",
    "NAME_VOTE_MIN_DATAPOINTS",
    "NAME_VOTE_MIN_SCORE",
    "POSE_MAX_ABS_PITCH",
    "POSE_MAX_ABS_YAW",
    "REVIEW_MODE_CONFIDENCE",
    "REVIEW_MODE_OFF",
    "REVIEW_MODE_REQUIRED",
    "ROUTE_ACCEPT",
    "ROUTE_EVIDENCE",
    "ROUTE_REVIEW",
    "SANDBOX_MERGE_COHESION",
    "SANDBOX_MERGE_SIMILARITY",
    "SANDBOX_SEARCH_THRESHOLD",
    "SANDBOX_WEAK_CORROBORATION",
    "SEARCH_BY_IMAGE_THRESHOLD",
    "TRACK_IOU_THRESHOLD",
    "TRACK_MAX_FRAME_GAP",
    "BoundingBox",
    "CelebrityVote",
    "ClusterMerges",
    "Detection",
    "GridCell",
    "GridPlan",
    "ProbeWindow",
    "Track",
    "assemble_tracks",
    "build_grid_plan",
    "celebrity_vote",
    "cell_for_canvas_box",
    "cluster_best_frames",
    "cluster_is_recurring",
    "config_int",
    "config_number",
    "detect_cuts",
    "hamming_distance",
    "merge_clusters",
    "mint_key",
    "plan_probe_windows",
    "pose_within_gate",
    "rank_faces_by_quality",
    "route_collection_match",
    "should_skip_dense_frames",
    "unmap_grid_box",
]

# ---------------------------------------------------------------------------
# Carried-over measurements
# ---------------------------------------------------------------------------

#: Distinct TRACKS required to treat a cluster as a real recurring identity. Tracks,
#: not frames: 200 consecutive frames of one person standing still is one appearance,
#: and counting frames would mint an identity from a single continuous shot.
MIN_APPEARANCES = 3

#: Floor passed to ``SearchFacesByImage``. Below this Rekognition is not asked to
#: return a match at all, so nothing weaker ever enters the evidence chain.
SEARCH_BY_IMAGE_THRESHOLD = 80.0

#: At or above, a tenant-collection match is worth a human's attention. This is where
#: the measured 85.0 legitimately belongs (see the module docstring).
IDENTITY_REVIEW_FLOOR = 85.0

#: At or above, a match may resolve WITHOUT a human — and only where the deployment
#: and the pipeline both allow it. New, not carried over.
IDENTITY_AUTO_ACCEPT = 99.0

#: A pipeline may raise the accept threshold but not lower it past here. Raising
#: review volume in the 85-99 band is the intended cost; that band is precisely where
#: a similarity score is ambiguous enough that a person should look.
IDENTITY_AUTO_ACCEPT_FLOOR = 95.0

#: Floor for the per-run clustering search, against the transient collection.
SANDBOX_SEARCH_THRESHOLD = 75.0

#: Similarity at which two per-run clusters merge outright.
SANDBOX_MERGE_SIMILARITY = 90.0

#: Weak matches needed to corroborate a merge below the strong threshold.
SANDBOX_WEAK_CORROBORATION = 2

#: Fraction of the SMALLER group's tracks that must take part in a bridging edge before
#: two groups merge — the cohesion requirement :func:`merge_clusters` applies when a
#: caller opts into one.
#:
#: Calibrated, not chosen, on the 2118 real tracks of run rg-7a0ce8aa-e97 against
#: crop-level identity labels (``tracking/scene-ops/calib_linkage.py``). Sweeping
#: 5%, 10%, 20%, 30% and 50%, nothing below 50% separates anything: cluster purity sits
#: at 91.8% from 5% through 30% against a baseline of 91.2%, and the largest cluster
#: moves only from 570 tracks to 557. At 50% purity reaches 95.3% because the one merge
#: that mattered finally fails its guard — a 142-track group of two actors splits into
#: 105 tracks that are one of them and 37 that are the other, both pure.
#:
#: It is deliberately NOT this function's default. See :func:`merge_clusters`.
SANDBOX_MERGE_COHESION = 0.5

#: The orders :func:`merge_clusters` can try qualifying pairs in under the cohesion guard.
#:
#: ``observed`` is the order the observations arrived in, and the default because it is
#: what every caller got before the choice existed. ``shared_neighbours`` sorts the pairs
#: by how many neighbours their two tracks share, so it does not depend on arrival order.
#: Why that matters is at :func:`_shared_neighbour_order`.
COHESION_ORDER_OBSERVED = "observed"
COHESION_ORDER_SHARED_NEIGHBOURS = "shared_neighbours"
COHESION_ORDERS = frozenset({COHESION_ORDER_OBSERVED, COHESION_ORDER_SHARED_NEIGHBOURS})

#: Celebrity votes required before a plurality name is considered at all.
NAME_VOTE_MIN_DATAPOINTS = 10

#: Minimum celebrity match score counted as a vote.
NAME_VOTE_MIN_SCORE = 90.0

#: Score at which ONE datapoint decides the name.
NAME_VOTE_INSTANT_SCORE = 95.0

#: Pose gates for frames used as identity evidence. A profile shot is a poor vector
#: and a worse thing to show a reviewer.
POSE_MAX_ABS_YAW = 20.0
POSE_MAX_ABS_PITCH = 20.0

# ---------------------------------------------------------------------------
# Rekognition behaviour bounds, treated as invariants
# ---------------------------------------------------------------------------

#: ``DetectFaces`` returns at most the 100 LARGEST faces per image, so a packed grid
#: multiplies faces per call and grid density has to be bounded. 6x5 at 320x216 per
#: cell fits a 1920x1080 canvas.
GRID_MAX_CELLS = 30

#: A grid call returning at least this many faces is treated as possibly truncated,
#: and the window is re-processed at half density — recursively, down to per-frame
#: calls. Crowd scenes cost more calls; they do not silently lose faces.
GRID_TRUNCATION_WATERMARK = 80

#: A crop whose runner-up face reaches this fraction of the primary's area is not a
#: single-face crop. ``SearchFacesByImage`` and ``IndexFaces`` both act on the largest
#: face, so such a crop searches or stores whichever happened to be bigger.
CROP_SECONDARY_FACE_AREA_RATIO = 0.3

#: Frame sampling. The managed ``mediaconvert-submit`` frame-sequence output takes an
#: INTEGER ``interval_seconds`` with a minimum of 1, so the default is covered exactly
#: by the managed path — but anything below 1 s needs ffmpeg extraction instead.
DEFAULT_FRAME_INTERVAL_SEC = 1.0
MIN_FRAME_INTERVAL_SEC = 0.2
MAX_FRAME_INTERVAL_SEC = 10.0

#: Track assembly. Two detections in consecutive sampled frames belong to the same
#: track when their boxes overlap this much.
TRACK_IOU_THRESHOLD = 0.3

#: Sampled frames a track may skip and still continue. At 1 fps a person turning away
#: for two seconds is the same person; allowing a longer gap starts merging people who
#: happen to stand in the same place.
TRACK_MAX_FRAME_GAP = 2

# ---------------------------------------------------------------------------
# Review policy
# ---------------------------------------------------------------------------

REVIEW_MODE_REQUIRED = "required"
REVIEW_MODE_CONFIDENCE = "confidence"
REVIEW_MODE_OFF = "off"

#: What a match is routed to. Three outcomes, and the names say what happens to the
#: match rather than how confident it was — the caller should not re-derive the band.
ROUTE_EVIDENCE = "evidence"
ROUTE_REVIEW = "review"
ROUTE_ACCEPT = "accept"


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BoundingBox:
    """A Rekognition-style normalised box: fractions of the image, not pixels.

    Normalised because a box has to survive being cut out of a grid cell and mapped
    back onto a source frame of a different size, and pixels would make every such
    step carry a resolution alongside it.
    """

    left: float
    top: float
    width: float
    height: float

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    @property
    def right(self) -> float:
        return self.left + self.width

    @property
    def bottom(self) -> float:
        return self.top + self.height

    def intersection_over_union(self, other: BoundingBox) -> float:
        """IoU, the track-continuity measure.

        Zero for disjoint boxes rather than a negative number, so a caller can compare
        against a threshold without a sign check.
        """
        overlap_width = min(self.right, other.right) - max(self.left, other.left)
        overlap_height = min(self.bottom, other.bottom) - max(self.top, other.top)
        if overlap_width <= 0 or overlap_height <= 0:
            return 0.0
        overlap = overlap_width * overlap_height
        union = self.area + other.area - overlap
        return overlap / union if union > 0 else 0.0

    def to_rekognition(self) -> dict[str, float]:
        return {"Left": self.left, "Top": self.top, "Width": self.width, "Height": self.height}

    @classmethod
    def from_rekognition(cls, box: dict[str, Any]) -> BoundingBox:
        return cls(
            left=float(box.get("Left") or 0.0),
            top=float(box.get("Top") or 0.0),
            width=float(box.get("Width") or 0.0),
            height=float(box.get("Height") or 0.0),
        )


@dataclass(frozen=True)
class GridCell:
    """One frame's slot in a packed grid: which frame, and where it landed."""

    frame_index: int
    column: int
    row: int
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class GridPlan:
    """A packing of N frames into one canvas, and the arithmetic to undo it."""

    canvas_width: int
    canvas_height: int
    columns: int
    rows: int
    cells: tuple[GridCell, ...]

    @property
    def frame_count(self) -> int:
        return len(self.cells)


def build_grid_plan(
    frame_indices: Sequence[int],
    *,
    canvas_width: int = 1920,
    canvas_height: int = 1080,
    max_cells: int = GRID_MAX_CELLS,
) -> GridPlan:
    """Pack frames into one canvas for a single ``DetectFaces`` call.

    Packing is the whole cost story: 3,600 sampled frames per content hour become
    ~120 grid calls rather than 3,600. The bound is
    :data:`GRID_MAX_CELLS`, and it exists because ``DetectFaces`` returns at most the
    100 largest faces per image — pack denser and a crowded window loses faces with no
    error to show for it.

    Raises:
        ValueError: on an empty frame list, a non-positive canvas, or more frames than
            ``max_cells``. The last one is a caller bug rather than something to
            silently truncate: dropping frames here would look like an asset in which
            those seconds contained no faces.
    """
    if not frame_indices:
        raise ValueError("a grid plan needs at least one frame")
    if len(frame_indices) > max_cells:
        raise ValueError(
            f"{len(frame_indices)} frames exceeds the {max_cells}-cell grid bound; "
            "split the window. Truncating would read downstream as 'no faces in "
            "those seconds' rather than as an error."
        )
    if canvas_width <= 0 or canvas_height <= 0:
        raise ValueError("a grid plan needs a positive canvas")

    columns, rows = _grid_shape(len(frame_indices), max_cells)
    cell_width = canvas_width // columns
    cell_height = canvas_height // rows
    if cell_width <= 0 or cell_height <= 0:
        raise ValueError(f"a {columns}x{rows} grid does not fit in {canvas_width}x{canvas_height}")

    cells = []
    for position, frame_index in enumerate(frame_indices):
        column = position % columns
        row = position // columns
        cells.append(
            GridCell(
                frame_index=frame_index,
                column=column,
                row=row,
                x=column * cell_width,
                y=row * cell_height,
                width=cell_width,
                height=cell_height,
            )
        )
    return GridPlan(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        columns=columns,
        rows=rows,
        cells=tuple(cells),
    )


def _grid_shape(count: int, max_cells: int) -> tuple[int, int]:
    """Choose the squarest columns x rows that holds ``count`` within ``max_cells``.

    Squarest rather than widest: cells keep an aspect ratio closer to the source
    frame, so a face occupies more of its cell and Rekognition sees more pixels of it.
    """
    best: tuple[int, int] | None = None
    for columns in range(1, max_cells + 1):
        rows = -(-count // columns)  # ceil
        if columns * rows > max_cells:
            continue
        # Squarest first; the FIRST candidate at a given |columns - rows| wins, which
        # for a tie means the taller grid (5x6 before 6x5 for 30 frames in 1920x1080).
        #
        # NOTE: `fit_in_cell`'s worked example below documents the opposite — 6x5 with
        # 320x216 cells and an 18px band above and below — while this function and
        # `tests/test_grid_roundtrip.py` are built around 5x6 with 384x180 cells and
        # horizontal bands. Both are internally coherent; they describe different
        # shapes. Left as-is deliberately: changing the tie-break changes the geometry
        # of every crop Rekognition sees, and the current shape is what the live UAT
        # run was validated against. Resolving which is intended is a separate call.
        if best is None or abs(columns - rows) < abs(best[0] - best[1]):
            best = (columns, rows)
    if best is None:  # pragma: no cover - guarded by the count check above
        raise ValueError(f"cannot fit {count} cells within {max_cells}")
    return best


@dataclass(frozen=True)
class CellPlacement:
    """Where a frame actually lands inside its cell, in canvas pixels.

    A frame is scaled to FIT its cell and centred, so unless its aspect ratio matches the
    cell's it occupies a letterboxed sub-rectangle with black margins on two sides. That
    sub-rectangle — not the cell — is the coordinate space a detection on the canvas is
    relative to.
    """

    x: int
    y: int
    width: int
    height: int


def fit_in_cell(frame_width: int, frame_height: int, cell: GridCell) -> CellPlacement:
    """Compute the letterboxed placement of a frame inside its cell.

    THE one definition of this arithmetic. It was previously implicit in
    ``imaging.compose_grid`` (three copies of it, one per face node) while
    :func:`unmap_grid_box` assumed a frame filled its cell — so composing and undoing
    disagreed for every frame whose aspect ratio differed from the cell's, which is the
    normal case.

    Worked example, the one that failed live: a 30-frame window packs 6x5 into 1920x1080,
    so a cell is 320x216 (ratio 1.48). A 1280x720 frame (1.78) scales by
    ``min(320/1280, 216/720) = 0.25`` to 320x180 and is centred with an 18px band above
    and below. Undoing with the full 216 then compresses every box vertically by 180/216
    and shifts it up by 18px. The box stays plausible — it is still inside the frame — so
    nothing raised; the CROP simply landed off the face, and Rekognition rejected it with
    ``InvalidParameterException: There are no faces in the image. Should be at least 1``,
    from ``face-cluster``, two nodes downstream of the mistake.
    """
    if frame_width <= 0 or frame_height <= 0:
        raise ValueError(f"a frame must have positive dimensions, got {frame_width}x{frame_height}")
    scale = min(cell.width / frame_width, cell.height / frame_height)
    drawn_width = max(1, round(frame_width * scale))
    drawn_height = max(1, round(frame_height * scale))
    return CellPlacement(
        # `//` to match `compose_grid`'s integer centring exactly. A round() here would
        # differ by a pixel on odd margins, and a one-pixel disagreement between placing
        # and undoing is the kind of thing that never shows up in a test with square
        # frames.
        x=cell.x + (cell.width - drawn_width) // 2,
        y=cell.y + (cell.height - drawn_height) // 2,
        width=drawn_width,
        height=drawn_height,
    )


def unmap_grid_box(
    box: BoundingBox,
    cell: GridCell,
    plan: GridPlan,
    *,
    frame_width: int | None = None,
    frame_height: int | None = None,
) -> BoundingBox:
    """Map a box detected on the grid canvas back onto its source frame.

    Without this every detection would carry canvas coordinates, and a crop cut from
    them would be of whichever frame happened to occupy that region — a different
    person entirely. The result is renormalised to the frame's DRAWN rectangle, so it is
    a box on the source frame regardless of the frame's own resolution.

    ``frame_width``/``frame_height`` are what make that correct. Given them, the drawn
    rectangle is recomputed with :func:`fit_in_cell` — the same arithmetic
    ``compose_grid`` places with. Without them this falls back to treating the frame as
    filling its cell, which is only true when the aspect ratios match; that fallback is
    the original behaviour and is kept solely so an older caller degrades rather than
    raising, since a frame whose ratio matches its cell is unaffected either way.
    """
    canvas_left = box.left * plan.canvas_width
    canvas_top = box.top * plan.canvas_height
    canvas_width = box.width * plan.canvas_width
    canvas_height = box.height * plan.canvas_height

    if frame_width and frame_height:
        placement = fit_in_cell(frame_width, frame_height, cell)
        origin_x, origin_y = placement.x, placement.y
        span_x, span_y = placement.width, placement.height
    else:
        origin_x, origin_y = cell.x, cell.y
        span_x, span_y = cell.width, cell.height

    return BoundingBox(
        left=(canvas_left - origin_x) / span_x,
        top=(canvas_top - origin_y) / span_y,
        width=canvas_width / span_x,
        height=canvas_height / span_y,
    )


def cell_for_canvas_box(box: BoundingBox, plan: GridPlan) -> GridCell | None:
    """Which cell a canvas-space detection belongs to, by its CENTRE.

    Centre rather than top-left: a face straddling a cell boundary would otherwise be
    attributed to the neighbouring frame, and the crop would come from the wrong
    second of video.
    """
    centre_x = (box.left + box.width / 2) * plan.canvas_width
    centre_y = (box.top + box.height / 2) * plan.canvas_height
    for cell in plan.cells:
        if cell.x <= centre_x < cell.x + cell.width and cell.y <= centre_y < cell.y + cell.height:
            return cell
    return None


# ---------------------------------------------------------------------------
# Probe planning
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProbeWindow:
    """A bounded group of frames processed as one ``face-detect`` invocation.

    Windows, not frames, are the ``map-items`` unit. A two-hour programme at 1 fps is
    7,200 frames — past the Map ceiling as individual items, and about 24 windows.
    The chunk boundary is also the retry boundary.
    """

    index: int
    frame_indices: tuple[int, ...]

    @property
    def frame_count(self) -> int:
        return len(self.frame_indices)


def plan_probe_windows(
    total_frames: int,
    *,
    frames_per_window: int = GRID_MAX_CELLS,
    skip_frames: Iterable[int] = (),
) -> list[ProbeWindow]:
    """Group frame indices into windows, skipping any the caller excluded.

    ``skip_frames`` is how the dense-skip predicate (:func:`should_skip_dense_frames`)
    reaches the plan: shots data can rule out long static stretches, and a window is
    built from what remains rather than from a contiguous range — otherwise skipping
    would leave half-empty grids and cost the same number of calls.

    Raises:
        ValueError: on a negative frame count or a non-positive window size.
    """
    if total_frames < 0:
        raise ValueError("total_frames cannot be negative")
    if frames_per_window < 1:
        raise ValueError("frames_per_window must be >= 1")

    excluded = set(skip_frames)
    kept = [index for index in range(total_frames) if index not in excluded]
    windows: list[ProbeWindow] = []
    for position in range(0, len(kept), frames_per_window):
        windows.append(
            ProbeWindow(
                index=len(windows),
                frame_indices=tuple(kept[position : position + frames_per_window]),
            )
        )
    return windows


def should_skip_dense_frames(
    frame_index: int,
    *,
    shot_boundaries: Sequence[int],
    keep_per_shot: int = 3,
) -> bool:
    """Whether a frame can be skipped because its shot is already well sampled.

    The predicate is only ever applied when a ``shots`` lane is available, and
    it keeps the FIRST ``keep_per_shot`` frames of each shot. First rather than evenly
    spaced because a shot's opening frames are where a new face enters — a person who
    appears mid-shot and leaves before the next boundary is rare, and one who is
    present throughout is caught by the frames that are kept.

    With no shot data every frame is kept: skipping on no information would trade
    recall for cost without knowing the rate.
    """
    if not shot_boundaries or keep_per_shot < 1:
        return False
    shot_start = 0
    for boundary in sorted(shot_boundaries):
        if boundary > frame_index:
            break
        shot_start = boundary
    return frame_index >= shot_start + keep_per_shot


# ---------------------------------------------------------------------------
# Cut detection and tracking
# ---------------------------------------------------------------------------


def hamming_distance(first: str, second: str) -> int:
    """Bit distance between two hex-encoded perceptual hashes.

    Raises:
        ValueError: on differing lengths or a non-hex digit. A silent 0 would read as
            "these frames are identical", which is exactly the wrong answer — it would
            suppress a cut and merge two shots into one track.
    """
    if len(first) != len(second):
        raise ValueError(
            f"cannot compare hashes of different lengths ({len(first)} vs {len(second)}); "
            "a wrong answer here suppresses a cut and merges two shots into one track"
        )
    return bin(int(first, 16) ^ int(second, 16)).count("1")


def detect_cuts(frame_hashes: Sequence[tuple[int, str]], *, threshold: int = 22) -> list[int]:
    """Frame indices at which the picture changed enough to be a cut.

    Cut detection is what bounds track assembly: without it a track continues across a
    shot change and two different people standing in the same part of frame become one
    track — and then one identity.

    ``frame_hashes`` is ``[(frame_index, hex_hash)]`` in sampled order. Frames with an
    unusable hash are treated as cuts: unknown continuity is not continuity.
    """
    cuts: list[int] = []
    previous: tuple[int, str] | None = None
    for frame_index, digest in frame_hashes:
        if not digest:
            cuts.append(frame_index)
            previous = None
            continue
        if previous is not None:
            try:
                if hamming_distance(previous[1], digest) >= threshold:
                    cuts.append(frame_index)
            except ValueError:
                cuts.append(frame_index)
        previous = (frame_index, digest)
    return cuts


@dataclass(frozen=True)
class Detection:
    """One face found in one frame, in SOURCE-frame coordinates."""

    frame_index: int
    box: BoundingBox
    confidence: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    sharpness: float = 0.0
    brightness: float = 0.0

    @property
    def pose_ok(self) -> bool:
        return pose_within_gate(self.yaw, self.pitch)


@dataclass
class Track:
    """One person's continuous presence within one shot."""

    track_id: str
    detections: list[Detection] = field(default_factory=list)

    @property
    def frame_span(self) -> tuple[int, int]:
        indices = [detection.frame_index for detection in self.detections]
        return (min(indices), max(indices)) if indices else (0, 0)

    @property
    def frame_count(self) -> int:
        return len(self.detections)

    def screen_time_ms(self, frame_interval_sec: float = DEFAULT_FRAME_INTERVAL_SEC) -> int:
        """Sampled presence, in milliseconds.

        Counts SAMPLED frames rather than the span between first and last. A track
        that skipped frames (a gap under :data:`TRACK_MAX_FRAME_GAP`) was not on
        screen during the gap, and charging it for that time would inflate the rollups
        that decide who a video is "about".
        """
        return round(self.frame_count * frame_interval_sec * 1000)


def pose_within_gate(
    yaw: float,
    pitch: float,
    *,
    max_abs_yaw: float = POSE_MAX_ABS_YAW,
    max_abs_pitch: float = POSE_MAX_ABS_PITCH,
) -> bool:
    """Whether a face is frontal enough to serve as identity evidence.

    A pose gate, NOT a quality gate. The distinction is the fairness finding: an
    absolute *quality* threshold rejected faces in a way that correlated with skin
    tone, while pose is a geometric property of where the head is pointing and carries
    no such correlation. A profile shot is a poor vector for anybody.
    """
    return abs(yaw) <= max_abs_yaw and abs(pitch) <= max_abs_pitch


def assemble_tracks(
    detections: Sequence[Detection],
    *,
    cuts: Iterable[int] = (),
    iou_threshold: float = TRACK_IOU_THRESHOLD,
    max_frame_gap: int = TRACK_MAX_FRAME_GAP,
    track_id_prefix: str = "trk",
) -> list[Track]:
    """Greedy IoU tracking within shots.

    Greedy rather than optimal-assignment: at 1 fps consecutive detections of one
    person overlap heavily and detections of different people rarely do, so the
    marginal accuracy of a Hungarian match does not pay for the dependency. Where it
    is genuinely ambiguous the cluster step fixes it by vector similarity, which is a
    better signal than geometry anyway.

    A cut TERMINATES every open track. Continuing across a cut is how two people who
    stand in the same part of frame become one track and then one identity.
    """
    cut_set = set(cuts)
    open_tracks: list[Track] = []
    closed: list[Track] = []
    counter = 0

    for frame_index in sorted({detection.frame_index for detection in detections}):
        if frame_index in cut_set:
            closed.extend(open_tracks)
            open_tracks = []

        frame_detections = [d for d in detections if d.frame_index == frame_index]
        # Largest first: a big, confident face should claim its track before a small
        # background one can take it on a marginal overlap.
        frame_detections.sort(key=lambda d: d.box.area, reverse=True)

        still_open: list[Track] = []
        for track in open_tracks:
            last_frame = track.frame_span[1]
            if frame_index - last_frame > max_frame_gap:
                closed.append(track)
            else:
                still_open.append(track)
        open_tracks = still_open

        claimed: set[int] = set()
        for detection in frame_detections:
            best_track = None
            best_iou = iou_threshold
            for position, track in enumerate(open_tracks):
                if position in claimed:
                    continue
                iou = track.detections[-1].box.intersection_over_union(detection.box)
                if iou >= best_iou:
                    best_iou = iou
                    best_track = position
            if best_track is None:
                counter += 1
                open_tracks.append(
                    Track(track_id=f"{track_id_prefix}-{counter:05d}", detections=[detection])
                )
                claimed.add(len(open_tracks) - 1)
            else:
                open_tracks[best_track].detections.append(detection)
                claimed.add(best_track)

    closed.extend(open_tracks)
    return sorted(closed, key=lambda track: (track.frame_span[0], track.track_id))


# ---------------------------------------------------------------------------
# Quality ranking — relative, never absolute
# ---------------------------------------------------------------------------


def rank_faces_by_quality(detections: Sequence[Detection]) -> list[Detection]:
    """Order detections best-first, RELATIVE to this set.

    No absolute floor on sharpness or brightness. That is the fairness measurement, not a
    style choice: on a two-hour broadcast the sharpness floor rejected 86.8% of faces
    and the brightness ceiling rejected 98-100% of the lightest-lit people's faces
    while passing 89% of a dark-skinned anchor's. A relative ranking always yields a
    best frame for every person present, whatever the lighting they were shot under.

    Pose IS applied, as a partition rather than a filter — frontal faces sort ahead of
    profiles, but a track with only profiles still produces a best frame instead of
    none. Losing a person entirely is worse than showing a reviewer an imperfect crop.
    """
    if not detections:
        return []

    # Computed ONCE for the set, not per detection. `sorted` calls the key function
    # once per element, and `_median` sorts the whole brightness list on every call —
    # so leaving these inside `score` made ranking one track O(n^2 log n) for a value
    # that cannot change between comparisons. The face pipeline ranks every track on a
    # 15-minute Lambda budget, which is exactly where that shows up.
    sharpness_values = [d.sharpness for d in detections]
    brightness_values = [d.brightness for d in detections]
    area_values = [d.box.area for d in detections]
    sharpness_low, sharpness_high = min(sharpness_values), max(sharpness_values)
    area_low, area_high = min(area_values), max(area_values)
    # Brightness is scored by distance from this asset's MEDIAN, not from an
    # absolute midpoint: "well exposed for this content" is the only version of
    # the question that does not encode an assumed skin tone.
    median_brightness = _median(brightness_values)
    brightness_spread = max(brightness_values) - min(brightness_values) or 1.0

    def score(detection: Detection) -> tuple[int, float]:
        relative_sharpness = _scale(detection.sharpness, sharpness_low, sharpness_high)
        relative_area = _scale(detection.box.area, area_low, area_high)
        brightness_penalty = abs(detection.brightness - median_brightness) / brightness_spread
        confidence = detection.confidence / 100.0 if detection.confidence else 0.0
        return (
            0 if detection.pose_ok else 1,
            -(
                0.4 * relative_sharpness
                + 0.3 * relative_area
                + 0.2 * confidence
                - 0.1 * brightness_penalty
            ),
        )

    return sorted(detections, key=score)


def _normalise(value: float, values: Sequence[float]) -> float:
    low, high = min(values), max(values)
    return _scale(value, low, high)


def _scale(value: float, low: float, high: float) -> float:
    """``_normalise`` against bounds already computed.

    Same contract, including the degenerate case: when every value in the set is equal
    there is no spread to place this one within, and 1.0 (rather than 0.0) keeps a
    single-detection track scoring as its own best frame.
    """
    if high <= low:
        return 1.0
    return (value - low) / (high - low)


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def cluster_best_frames(
    tracks: Sequence[Track], *, per_cluster: int = NAME_VOTE_MIN_DATAPOINTS
) -> list[Detection]:
    """Best frames across a cluster's tracks, one per track before a second from any.

    Round-robin across tracks rather than "top N overall", because the top N of a
    cluster are usually all from its longest track — the same pose, the same second of
    video, and a celebrity vote over ten near-identical frames is one datapoint
    wearing ten hats. Spreading across tracks is what makes
    :data:`NAME_VOTE_MIN_DATAPOINTS` mean something.
    """
    if per_cluster < 1:
        raise ValueError("per_cluster must be >= 1")
    ranked_per_track = [rank_faces_by_quality(track.detections) for track in tracks]
    picked: list[Detection] = []
    depth = 0
    while len(picked) < per_cluster:
        added = False
        for ranked in ranked_per_track:
            if depth < len(ranked):
                picked.append(ranked[depth])
                added = True
                if len(picked) >= per_cluster:
                    break
        if not added:
            break
        depth += 1
    return picked


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClusterMerges:
    """The merge decision for one run: which track groups are the same person."""

    groups: tuple[tuple[str, ...], ...]

    def cluster_for(self, track_id: str) -> int | None:
        for index, group in enumerate(self.groups):
            if track_id in group:
                return index
        return None


def _qualifying_pairs(
    strong: Sequence[tuple[str, str]],
    weak_counts: Counter[tuple[str, str]],
    weak_corroboration: int,
) -> list[tuple[str, str]]:
    """The pairs the two tiers would merge on, deduplicated, strong tier first.

    Deduplicated because ``strong`` carries one entry per crop-pair observation and the
    same track pair legitimately appears several times — which the single-linkage path
    does not care about, since unioning an already-joined pair is a no-op, but the
    cohesion path does: it counts how many DISTINCT tracks bridge two groups, and a
    repeated pair would otherwise let one track's three crops look like three tracks.
    """
    ordered: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for pair in strong:
        if pair not in seen:
            seen.add(pair)
            ordered.append(pair)
    for pair, count in weak_counts.items():
        if count >= weak_corroboration and pair not in seen:
            seen.add(pair)
            ordered.append(pair)
    return ordered


def _shared_neighbour_order(
    qualifying: Sequence[tuple[str, str]],
    best_similarity: dict[tuple[str, str], float],
) -> list[tuple[str, str]]:
    """The qualifying pairs, most shared neighbours first, independent of arrival order.

    The score of a pair is the Jaccard overlap of its two tracks' OTHER neighbours in the
    qualifying graph. Ties break on the best similarity seen for the pair, then on the
    pair itself, so the result is a function of the graph alone.

    WHY THE ORDER DECIDES THE RESULT. The guard compares groups, and a group that does not
    exist yet cannot be compared. Tried in arrival order, a track of actor B can be
    examined while it is still a singleton, and a singleton needs only one edge to join,
    so one wrong match puts it inside actor A's group. Once enough of B's tracks have
    joined A one at a time, B's own group, when it forms, is bridged into A by its own
    members and the guard passes. `face-cluster` sorted its observations by Rekognition
    FaceId pairs, which are new random uuids on every run.

    MEASURED on the captured similarity graph of a 55-minute drama (2118 tracks, 15804
    qualifying pairs, `tracking/scene-ops/_order_sensitivity.py`): over 30 random arrival
    orders at coverage 0.5, the lead actor's group swallowed a second actor 17 times and
    an actress's group swallowed another actress 17 times. Two live runs of the same
    episode came out one each way.

    WHY SHARED NEIGHBOURS. Two tracks of one person match many of the same other tracks.
    A wrong match between two people's tracks shares almost none, because each side's
    other neighbours are its own person. Sorting by that overlap lets each person's group
    form before any cross edge is tried, which is the order the guard needs. Sorting by
    similarity alone does not: the wrong matches measured at 99.9-100, as high as the
    right ones, and that order merged the lead actor and the second actor on every input.
    """
    neighbours: dict[str, set[str]] = {}
    for first, second in qualifying:
        neighbours.setdefault(first, set()).add(second)
        neighbours.setdefault(second, set()).add(first)

    def score(pair: tuple[str, str]) -> tuple[float, float, tuple[str, str]]:
        first, second = pair
        mine = neighbours[first] - {second}
        theirs = neighbours[second] - {first}
        union = mine | theirs
        overlap = len(mine & theirs) / len(union) if union else 0.0
        return (-overlap, -best_similarity.get(pair, 0.0), pair)

    return sorted(dict.fromkeys(qualifying), key=score)


def _merge_cohesively(
    parent: dict[str, str],
    find: Any,
    qualifying: Sequence[tuple[str, str]],
    *,
    coverage: float,
    both_sides: bool = False,
) -> None:
    """Union the qualifying pairs, but only where the two GROUPS are cohesive.

    Mutates ``parent`` in place, exactly as the single-linkage path's ``union`` does, so
    the caller's grouping and ordering code is untouched.

    A pair whose groups are not yet cohesive enough is DEFERRED AND RETRIED rather than
    discarded, to a fixpoint. Groups only ever grow, so a pair that is under-bridged now
    may be adequately bridged once its neighbours have merged; discarding on first
    failure would make the outcome depend on the order pairs happen to arrive in, and
    that order is observation order, which carries no information about cohesion. The
    loop terminates because each pass either performs at least one union — and there are
    at most ``len(parent) - 1`` of those — or breaks having made no progress.

    ``both_sides`` asks the same of the LARGER group: as many of its tracks as the
    smaller side needs must also take part in a bridging edge. Without it, one track
    holding crops of two people bridges two whole groups from one side. Measured on the
    lead actor's group: one track had 22 edges into the second actor's tracks and 30 into
    the lead's, and once it sat inside the lead's group, 22 of the second actor's 41
    tracks bridged into it and passed the one-sided guard. From the lead's side that is
    one track. A real split of one person passes either way, because two halves of one
    person bridge each other from both sides.
    """
    members: dict[str, set[str]] = {track: {track} for track in parent}
    incident: dict[str, list[tuple[str, str]]] = {}
    for pair in qualifying:
        incident.setdefault(pair[0], []).append(pair)
        incident.setdefault(pair[1], []).append(pair)

    pending = list(qualifying)
    while pending:
        deferred: list[tuple[str, str]] = []
        progressed = False
        for pair in pending:
            root_a, root_b = find(pair[0]), find(pair[1])
            if root_a == root_b:
                continue
            group_a, group_b = members[root_a], members[root_b]
            smaller, larger = (
                (group_a, group_b) if len(group_a) <= len(group_b) else (group_b, group_a)
            )
            bridging: set[str] = set()
            reached: set[str] = set()
            for track in smaller:
                for edge in incident.get(track, ()):
                    other = edge[1] if edge[0] == track else edge[0]
                    if other in larger:
                        bridging.add(track)
                        reached.add(other)
            # Ceiling, and never below one: a singleton can supply exactly one bridging
            # track, so any coverage leaves small merges behaving as single linkage and
            # only merges big enough to fuse two identities have anything to prove.
            needed = max(1, math.ceil(len(smaller) * coverage))
            if len(bridging) < needed or (both_sides and len(reached) < needed):
                deferred.append(pair)
                continue
            low, high = sorted((root_a, root_b))
            parent[high] = low
            members[low] = members[low] | members[high]
            del members[high]
            progressed = True
        if not progressed:
            return
        pending = deferred


def merge_clusters(
    track_ids: Sequence[str],
    observations: Iterable[tuple[str, str, float]],
    *,
    strong_threshold: float = SANDBOX_MERGE_SIMILARITY,
    weak_threshold: float = SANDBOX_SEARCH_THRESHOLD,
    weak_corroboration: int = SANDBOX_WEAK_CORROBORATION,
    cohesion_coverage: float = 0.0,
    cohesion_order: str = COHESION_ORDER_OBSERVED,
    cohesion_both_sides: bool = False,
) -> ClusterMerges:
    """Two-tier merge: one strong match, or several weak ones, joins two tracks.

    The two tiers exist because a single strong similarity is trustworthy and a single
    weak one is not — but *several* weak ones between the same pair are, and a
    one-tier design has to choose between losing those (too high a bar, one person
    becomes several clusters) and merging on noise (too low, two people become one).
    Corroboration buys both.

    ``observations`` is a SEQUENCE of ``(track_a, track_b, similarity)`` — one entry per
    ``SearchFaces`` result, so the same pair legitimately appears several times. It is
    deliberately not a mapping keyed by pair: a dict holds one value per key, so a
    mapping cannot represent "we saw this pair weakly three times", and the
    corroboration tier would be unreachable while looking implemented. Either ordering
    of a pair is accepted, since a caller obliged to normalise pair ordering correctly
    will eventually not.

    ``cohesion_coverage`` adds a THIRD requirement, on the groups rather than the pair.
    At ``0.0`` — the default — a qualifying edge merges outright, which is single
    linkage and is what every caller got before the parameter existed. Above it, the
    two groups must additionally be bridged by qualifying edges reaching that fraction
    of the SMALLER group's tracks, so a 142-track group and a 37-track one need 19 of
    the smaller one's tracks to have a qualifying edge into the larger before they
    become one person. See :data:`SANDBOX_MERGE_COHESION` for the calibration.

    **The default is 0.0 on purpose, and it must stay there.** This layer ships to every
    node at once, while a node's behaviour is pinned by its own version. A default that
    enabled cohesion would change the output of the already-deployed ``face-cluster``
    1.1.1 — which calls this without the argument — the moment the layer was rebuilt,
    with no node version to attribute the change to and nothing in any manifest to say
    it happened. Opting in belongs to the caller, so it lands with a node version that
    can be pinned, released and rolled back.

    WHY A COVERAGE FRACTION AND NOT A MINIMUM EDGE COUNT. A fixed count above 1 cannot
    bootstrap: two singletons can be bridged by at most one pair, so requiring two
    makes the FIRST merge impossible, no group ever grows, and every track stays alone.
    Measured during calibration, a minimum of 2, 3 or 5 all returned 2118 clusters of
    one track at 100% purity — which reads as a spectacular result and is an artefact.
    A fraction of the smaller group is self-scaling: at any coverage a singleton needs
    the one edge it can supply, so small merges behave exactly as before and only
    merges large enough to fuse two identities have anything to prove.

    ``cohesion_order`` and ``cohesion_both_sides`` refine the guard and need it on, so
    they are refused with ``cohesion_coverage`` 0 rather than silently doing nothing.
    ``cohesion_order="shared_neighbours"`` makes the result independent of the order the
    observations arrive in (:func:`_shared_neighbour_order`); ``cohesion_both_sides``
    applies the coverage to the larger group as well (:func:`_merge_cohesively`). Both
    default to the behaviour callers had before they existed, for the reason above.

    Groups are returned in first-appearance order of their lowest member, so cluster
    ids are STABLE within a run — which is what makes them a usable join key across
    ``face-cluster`` → ``face-name`` → ``face-suggest`` → ``face-resolve``, and what
    makes a retried chunk converge.
    """
    if weak_corroboration < 1:
        raise ValueError("weak_corroboration must be >= 1")
    if not 0.0 <= cohesion_coverage <= 1.0:
        raise ValueError("cohesion_coverage must be between 0.0 and 1.0")
    if cohesion_order not in COHESION_ORDERS:
        raise ValueError(f"cohesion_order must be one of {sorted(COHESION_ORDERS)}")
    refines = cohesion_order != COHESION_ORDER_OBSERVED or cohesion_both_sides
    if refines and cohesion_coverage <= 0.0:
        raise ValueError(
            "cohesion_order and cohesion_both_sides refine the cohesion guard, so they "
            "need cohesion_coverage above 0"
        )

    parent = {track_id: track_id for track_id in track_ids}

    def find(track_id: str) -> str:
        while parent[track_id] != track_id:
            parent[track_id] = parent[parent[track_id]]
            track_id = parent[track_id]
        return track_id

    def union(first: str, second: str) -> None:
        root_a, root_b = find(first), find(second)
        if root_a != root_b:
            # Lower id wins, so the group's representative does not depend on
            # iteration order — the stability the docstring promises.
            low, high = sorted((root_a, root_b))
            parent[high] = low

    strong: list[tuple[str, str]] = []
    weak_counts: Counter[tuple[str, str]] = Counter()
    best_similarity: dict[tuple[str, str], float] = {}
    for first, second, similarity in observations:
        if first == second or first not in parent or second not in parent:
            continue
        pair = (first, second) if first <= second else (second, first)
        if similarity > best_similarity.get(pair, float("-inf")):
            best_similarity[pair] = similarity
        if similarity >= strong_threshold:
            strong.append(pair)
        elif similarity >= weak_threshold:
            weak_counts[pair] += 1

    if cohesion_coverage <= 0.0:
        # Strong merges first, then corroborated weak ones. Order matters only for the
        # representative choice, and the sorted-low-wins rule above already fixes that —
        # but doing strong first keeps the weak tier from ever being what joined a pair
        # that a strong match would have joined anyway.
        for first, second in strong:
            union(first, second)
        for (first, second), count in weak_counts.items():
            if count >= weak_corroboration:
                union(first, second)
    else:
        qualifying = _qualifying_pairs(strong, weak_counts, weak_corroboration)
        if cohesion_order == COHESION_ORDER_SHARED_NEIGHBOURS:
            qualifying = _shared_neighbour_order(qualifying, best_similarity)
        _merge_cohesively(
            parent,
            find,
            qualifying,
            coverage=cohesion_coverage,
            both_sides=cohesion_both_sides,
        )

    grouped: dict[str, list[str]] = {}
    for track_id in track_ids:
        grouped.setdefault(find(track_id), []).append(track_id)

    ordered = sorted(grouped.items(), key=lambda item: track_ids.index(item[1][0]))
    return ClusterMerges(groups=tuple(tuple(members) for _root, members in ordered))


def cluster_is_recurring(track_count: int, *, min_appearances: int = MIN_APPEARANCES) -> bool:
    """Whether a cluster has enough DISTINCT TRACKS to be a real identity.

    Tracks, not frames — 200 consecutive frames of one person standing still is one
    appearance, and counting frames would mint an identity from a single shot.
    """
    return track_count >= min_appearances


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CelebrityVote:
    """The plurality outcome for one cluster."""

    name: str = ""
    score: float = 0.0
    datapoints: int = 0
    instant: bool = False
    #: The provider's stable celebrity id (Rekognition ``Id``), when the caller
    #: supplied one per match. Empty for two-tuple callers — ``face-name`` 1.0.0
    #: predates the field and stays frozen at that shape. The id is what lets a
    #: naming decision bind durable evidence (person-evidence-bindings F1): a
    #: NAME is a display string, an ID is a lookup key.
    celebrity_id: str = ""

    @property
    def decided(self) -> bool:
        return bool(self.name)


def celebrity_vote(
    matches: Sequence[tuple[str, float] | tuple[str, float, str]],
    *,
    min_datapoints: int = NAME_VOTE_MIN_DATAPOINTS,
    min_score: float = NAME_VOTE_MIN_SCORE,
    instant_score: float = NAME_VOTE_INSTANT_SCORE,
) -> CelebrityVote:
    """Plurality vote over a cluster's ``RecognizeCelebrities`` results.

    ``matches`` is ``[(name, score)]`` or ``[(name, score, celebrity_id)]``, one
    per best-frame call — the third element is additive so the two shipped
    callers (``face-name`` 1.0.0 without ids, 1.1.0 with) share one vote. Votes
    below ``min_score`` are not counted at all — a weak celebrity guess is noise,
    and counting it lets ten weak guesses outvote one strong one.

    Two ways to decide, and both are needed. A single match at or above
    ``instant_score`` decides outright: an unambiguous public figure should not need
    ten frames to confirm, and demanding them would leave a plainly recognisable
    person unnamed on short content. Otherwise a plurality needs ``min_datapoints``
    counted votes, which is what stops one lucky frame naming somebody.

    Ties go to no decision. A tie between two names is precisely the case where a
    person should look, and picking either would fabricate confidence.

    The winner's ``celebrity_id`` is taken from its highest-scored counted match.
    Rekognition's id is stable per public figure, so the matches for one name
    should agree; taking the strongest match's id means a provider glitch on a
    weak frame cannot poison the binding a strong frame earned.
    """
    counted = [
        (row[0], row[1], str(row[2]) if len(row) > 2 else "")
        for row in matches
        if row[0] and row[1] >= min_score
    ]
    if not counted:
        return CelebrityVote()

    best_name, best_score, best_id = max(counted, key=lambda item: item[1])
    if best_score >= instant_score:
        return CelebrityVote(
            name=best_name,
            score=best_score,
            datapoints=sum(1 for name, _, _ in counted if name == best_name),
            instant=True,
            celebrity_id=best_id,
        )

    if len(counted) < min_datapoints:
        return CelebrityVote()

    tally = Counter(name for name, _, _ in counted)
    ordered = tally.most_common()
    if len(ordered) > 1 and ordered[0][1] == ordered[1][1]:
        return CelebrityVote()

    winner = ordered[0][0]
    winner_rows = [(score, cid) for name, score, cid in counted if name == winner]
    top_score, top_id = max(winner_rows, key=lambda row: row[0])
    return CelebrityVote(
        name=winner,
        score=top_score,
        datapoints=len(winner_rows),
        celebrity_id=top_id,
    )


# ---------------------------------------------------------------------------
# Match routing
# ---------------------------------------------------------------------------


def route_collection_match(
    similarity: float,
    *,
    review_mode: str,
    auto_accept: float = IDENTITY_AUTO_ACCEPT,
    review_floor: float = IDENTITY_REVIEW_FLOOR,
    suppressed: bool = False,
) -> str:
    """What happens to a tenant-collection match: evidence, review, or accept.

    The bands are the fairness finding's: below ``review_floor`` is evidence only,
    ``review_floor`` to
    ``auto_accept`` is a review, at or above ``auto_accept`` is eligible for
    unattended acceptance. ``review_mode`` then decides who may act:

    * ``required`` — every resolution is a review, whatever the score. A match above
      the accept band still becomes a review, pre-filled.
    * ``confidence`` — the bands apply as written.
    * ``off`` — no reviews exist, so the review band folds into evidence-only. A match
      in 85-99 is retained as evidence and resolves nothing, rather than being
      promoted to an acceptance it did not earn.

    ``suppressed`` is a live negative constraint on the pair. It collapses
    every outcome to evidence: a human's "keep these distinct" is never overridden by
    automation, and it is checked here rather than by each caller so no path can
    forget it.

    Raises:
        ValueError: on an unknown ``review_mode``, or an ``auto_accept`` below
            :data:`IDENTITY_AUTO_ACCEPT_FLOOR` — which pipeline deploy also rejects,
            but this is the last point before a match is acted on.
    """
    if review_mode not in (REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF):
        raise ValueError(
            f"unknown review_mode {review_mode!r}; expected one of "
            f"{REVIEW_MODE_REQUIRED}, {REVIEW_MODE_CONFIDENCE}, {REVIEW_MODE_OFF}"
        )
    if auto_accept < IDENTITY_AUTO_ACCEPT_FLOOR:
        raise ValueError(
            f"auto_accept {auto_accept} is below the {IDENTITY_AUTO_ACCEPT_FLOOR} floor; "
            "a lower value is rejected at pipeline deploy"
        )

    if suppressed or similarity < review_floor:
        return ROUTE_EVIDENCE
    if review_mode == REVIEW_MODE_REQUIRED:
        return ROUTE_REVIEW
    if similarity >= auto_accept:
        return ROUTE_ACCEPT
    # In the review band: a review if reviews exist, otherwise evidence. Never an
    # acceptance — turning reviews off must not promote matches that needed one.
    return ROUTE_REVIEW if review_mode == REVIEW_MODE_CONFIDENCE else ROUTE_EVIDENCE


def config_number(config: dict[str, Any], key: str, default: float) -> float:
    """Read a numeric node-config value, distinguishing ABSENT from zero.

    ``config.get(key) or default`` is the obvious spelling and it is wrong for every
    number in this pipeline: ``0`` is falsy, so an explicit zero silently becomes the
    default. That turns a configuration error worth an error message into a run that
    quietly used a value nobody chose — a threshold of 0 meaning "no floor" would become
    the shipped floor, and a frame interval of 0 would produce timestamps that are all
    wrong while the run reports success.

    Shared across the seven face nodes rather than copied into each, because six copies
    of a subtle default rule is six chances to write the ``or`` version by mistake.

    Raises:
        ValueError: when the value is present but not a number, naming the key.
    """
    value = config.get(key)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number, got {value!r}") from None


def config_int(
    config: dict[str, Any], key: str, default: int, *, minimum: int | None = None
) -> int:
    """:func:`config_number` for an integer, with an optional lower bound."""
    value = int(config_number(config, key, default))
    if minimum is not None and value < minimum:
        raise ValueError(f"{key} must be at least {minimum}, got {value}")
    return value


def mint_key(tenant_id: str, asset_id: str, run_id: str, cluster_id: str) -> str:
    """The idempotency key an unattended mint is derived from.

    Keyed on the candidate record's own identity, which is stable across retries of the
    same run because cluster ids are stable within a run. A ``face-resolve`` chunk that
    dies after minting 12 of 20 identities is the NORMAL case, not the exception —
    without this the retry mints 12 duplicates, which is precisely the defect a stable
    canonical id exists to prevent.

    Raises:
        ValueError: on any empty component. A key missing a component would collide
            across whatever it omitted — every cluster in a run, say — and converge two
            different people onto one entity.
    """
    parts = {
        "tenant_id": tenant_id,
        "asset_id": asset_id,
        "run_id": run_id,
        "cluster_id": cluster_id,
    }
    missing = sorted(name for name, value in parts.items() if not value or not str(value).strip())
    if missing:
        raise ValueError(
            f"a mint key requires {', '.join(missing)}: a key missing a component "
            "collides across whatever it omitted, converging two people onto one entity"
        )
    return ":".join(
        str(parts[name]).strip() for name in ("tenant_id", "asset_id", "run_id", "cluster_id")
    )


def celebrity_mint_key(tenant_id: str, *, celebrity_id: str = "", name: str = "") -> str:
    """The idempotency key for an identity a celebrity vote has already NAMED.

    A deliberate, evidence-backed collision — the one case where converging clusters onto
    a single entity is correct rather than the bug :func:`mint_key` warns about. That key
    includes the asset, run and cluster precisely because two unnamed clusters might be two
    people; here the naming node has already decided they are the same named person, above
    its own score and datapoint thresholds, so keying on the cluster would mint one identity
    per camera angle.

    It is not a micro-optimisation. Clustering splits a person across scenes, and on an
    asset's FIRST run the tenant collection is empty, so match-before-mint cannot help —
    every cluster falls through to mint. Measured on one news asset: nine clusters of the
    same person, each at 100%, became nine separate identities. Keyed this way they are one.

    Scope is the tenant and nothing else, so the same person converges across assets and
    runs too — an identity that already exists is read back rather than duplicated.

    ``celebrity_id`` is preferred and ``name`` is the fallback, because a name is a display
    string and an id is a lookup key: two people can share a name, and a provider can
    change a display name without changing who it points at. ``face-name`` only emits the id
    from 1.1.0 onward, and the pipeline template still pins 1.0.0, so the fallback is the
    live path rather than defensive padding — hence both are accepted and the id simply wins
    when present.

    The name fallback is normalised for case and internal whitespace so trivially different
    spellings of one canonical name do not fork. Punctuation is KEPT: apostrophes and
    periods are part of the canonical names the provider returns (``Gail O'Neill``), and
    stripping them would risk merging genuinely different names.

    Raises:
        ValueError: when neither component is supplied. With no evidence of WHO this is
            there is no natural key, and the caller must fall back to :func:`mint_key`
            rather than have one bucket silently collect every unnamed person.
    """
    resolved_tenant = str(tenant_id or "").strip()
    resolved_id = str(celebrity_id or "").strip()
    resolved_name = " ".join(str(name or "").split()).casefold()
    if not resolved_tenant:
        raise ValueError("a celebrity mint key requires tenant_id")
    if not resolved_id and not resolved_name:
        raise ValueError(
            "a celebrity mint key requires celebrity_id or name: without either there is "
            "no evidence of who the identity is, and every unnamed cluster would collide "
            "onto one entity"
        )
    return f"{resolved_tenant}:celebrity:{resolved_id or resolved_name}"
