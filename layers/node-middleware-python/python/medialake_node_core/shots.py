"""Shot-detection algorithm and calibrated constants.

Three nodes share this: ``shot-plan``, ``shot-embed`` and ``shot-detect``. They cannot
import from each other — each is its own Lambda artifact — so the shared logic lives in
the middleware layer, on the same terms as :mod:`medialake_node_core.faces` and
:mod:`medialake_node_core.voices`.

Everything here is **pure**: no AWS, no I/O, no clock, no ONNX. The embeddings arrive as
lists of floats from whoever computed them, which is what makes the thresholds below
testable without a model.

**THE CALIBRATION WARNING, which is the single most important thing in this module.**
Every distance threshold here was measured with ``EMBED_GEOMETRY = "letterbox"``. The
external source says so explicitly, and the geometry is *selectable* — ``crop`` and
``squeeze`` (anamorphic) both produce perfectly valid-looking embeddings and silently
de-calibrate every number below. There is no error, no warning at the point of use, and
no way to detect it from the output: the shots just come out subtly wrong. So the
geometry is treated as **part of the calibration** rather than as a tuning knob, and
:data:`EMBED_GEOMETRY` is the value every caller must send.

**Why a port rather than a managed detector.** Rekognition Video
``StartSegmentDetection`` is priced per minute of video analysed; on a library of
long-form broadcast material that is a bill that never stops, for something the port
does once. The port also does five things a managed cut detector does not: adaptive
zoom-in (so the cost is not "embed every frame"), sync-pop/flash-frame healing
(broadcast-specific knowledge), fade and drift splits (a dissolve never exceeds the
frame-to-frame threshold but accumulates over a second), recurrence grouping, and
reusable 384-d embeddings.

"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

__all__ = [
    "COARSE_FPS",
    "COSDIST_THRESHOLD",
    "DRIFT_SPLIT_MIN_DURATION_SECONDS",
    "DRIFT_SPLIT_MIN_SIDE_SECONDS",
    "DRIFT_SPLIT_THRESHOLD",
    "DRIFT_STRIDE_SECONDS",
    "EMBED_GEOMETRY",
    "FADE_SPLIT_THRESHOLD",
    "MAX_ADJACENT_MERGE_DURATION",
    "MAX_EMBED_BATCH",
    "MIN_RECURRENCE_COUNT",
    "MIN_SHOT_DURATION",
    "SHOT_TYPES",
    "SHOT_TYPE_BLACK",
    "SHOT_TYPE_CONTENT",
    "SHOT_TYPE_STATIC",
    "SYNC_POP_ENTROPY_MAX",
    "SYNC_POP_THRESHOLD",
    "Anomaly",
    "Shot",
    "absorb_peaks",
    "assert_grid_calibrated",
    "assert_no_gaps",
    "classify_shot",
    "coarse_frame_stride",
    "consecutive_distances",
    "cosine_distance",
    "embed_request_options",
    "find_drift_splits",
    "find_fade_splits",
    "grid_is_calibrated",
    "group_recurrences",
    "heal_anomalies",
    "mean_vector",
    "plan_embed_batches",
    "reconcile_shots",
    "shots_from_boundaries",
    "zoom_regions",
]

# =============================================================================
# Calibrated constants — measurements, not preferences
# =============================================================================

#: Preprocessing geometry every distance threshold below was measured on.
#:
#: NOT a tuning knob. `crop` and `squeeze` are selectable in the source and both
#: de-calibrate everything here with no observable symptom. The Models Service accepts
#: them and logs a warning; this module does not offer them at all.
EMBED_GEOMETRY = "letterbox"

#: Frames per second on the COARSE grid. The whole cost argument rests on this: at 4 fps
#: a two-hour programme is ~29k embeddings rather than ~216k, and only the regions that
#: look like boundaries get re-extracted frame-accurately.
COARSE_FPS = 4

#: Cosine distance above which consecutive frames are treated as a possible cut.
#:
#: 0.20 is the reference's ``shot_boundary_threshold``
#: (`lib/input_schema.py`, and the default in `run_dino_v2_model` and
#: `probe_video_for_chunk_transcode`). This value was 0.10 until it was checked against
#: the implementation this module says it transcribes — a transcription error, not a
#: calibration choice, and the one that made every count below wrong.
#:
#: MEASURED, on two assets, against the reference pipeline's own output on the same
#: source files (greedy one-to-one boundary matching at +/-0.5s, which is two coarse
#: frames; counting every near-duplicate as a match flatters precision by double-counting
#: one true cut):
#:
#:                          ours    reference   ratio   recall  precision
#:     Ironwood   55 min     1918 ->       805   2.38x    95.4%      40.0%   at 0.10
#:                           875 ->       805   1.09x    89.9%      82.7%   at 0.20
#:     Meridian  12 min      188 ->        94   2.00x    96.8%      48.4%   at 0.10
#:                            98 ->        94   1.04x    87.2%      83.7%   at 0.20
#:
#: Recall barely moves and precision doubles: at 0.10 the detector was not finding more
#: cuts, it was inventing them. The residual ~10% recall gap is the COARSE GRID and is not
#: a threshold question — the reference resolves shots shorter than one 0.25 s coarse
#: frame (14 of its 805 on Ironwood), which this grid cannot address at any threshold.
#:
#: A sweep found F1 peaking near 0.28 on both assets (0.98x the reference count). That is
#: NOT shipped: it was fitted against the reference's own output, so adopting it would be
#: tuning to the thing we are being compared with, and it would replace a transcribed
#: value with a local one in a module whose whole discipline is that these are transcribed.
COSDIST_THRESHOLD = 0.20

#: Distance below which the frames either side of a single-frame anomaly count as "the
#: same shot", making the odd frame out an artefact rather than a cut.
SYNC_POP_THRESHOLD = 0.10

#: Luma entropy below which a healed single-frame anomaly is a SYNC POP (a
#: monochrome-solid frame) rather than a FLASH FRAME (lightning, exposure flicker, a
#: glitch). Entropy, not brightness: a solid frame is solid whether it is black or white,
#: and a brightness test would call a white flash a sync pop.
SYNC_POP_ENTROPY_MAX = 1.0

#: Distance above which a boundary is a hard fade rather than a cut, and the shot is
#: SPLIT at it during reconcile.
FADE_SPLIT_THRESHOLD = 0.45

#: Peak 1-second-stride cosine distance above which a VERY LONG shot is split, even
#: though no consecutive pair crossed :data:`COSDIST_THRESHOLD`. The dissolve case —
#: gradual drift a frame-to-frame detector cannot see by construction, because no single
#: step is large. The reference measured 0.41-0.94 on confirmed false merges against
#: <0.40 on almost all legitimate long shots.
DRIFT_SPLIT_THRESHOLD = 0.40

#: The stride the drift distance is measured ACROSS — frame ``i`` against the frame one
#: second later. NOT a window to accumulate over; see :func:`find_drift_splits`.
DRIFT_STRIDE_SECONDS = 1.0

#: Only shots longer than this are drift-split candidates. The reference's
#: ``drift_split_min_duration_sec``, and the gate that makes this pass a RESCUE rather
#: than a general splitter: a single shot over a minute is a-priori improbable in edited
#: content, so a drift inside one is evidence of a missed boundary. Measured on two real
#: assets, no shot survives peak absorption at this length and the pass fires zero times —
#: which is the correct behaviour for material that has no false merges.
DRIFT_SPLIT_MIN_DURATION_SECONDS = 60.0

#: Each side of a drift split must be at least this long. The reference's
#: ``drift_split_min_side_sec``; without it a peak hugging a shot edge wins the argmax and
#: carves off a sliver instead of finding the transition.
DRIFT_SPLIT_MIN_SIDE_SECONDS = 2.0

#: Shots shorter than this are merged into a neighbour. Below a quarter second nothing
#: downstream can use a shot: a probe plan cannot sample it and a reviewer cannot see it.
MIN_SHOT_DURATION = 0.25

#: Runaway guard on the merge pass. Without it, a chain of short shots across a
#: commercial break can merge into one arbitrarily long "shot" that spans unrelated
#: content — the merge is meant to clean up noise, not to swallow a programme.
MAX_ADJACENT_MERGE_DURATION = 30.0

#: How many times a shot must recur before it is a recurrence GROUP. Two similar shots
#: are a coincidence; three is the anchor desk.
MIN_RECURRENCE_COUNT = 3

#: Frames per embed call, sized by the SYNCHRONOUS TIME BUDGET rather than by the route's
#: item cap.
#:
#: The route's ceiling is 256 and the inference container's is 256; this is deliberately
#: lower, because the binding constraint is time, not count. Media embedding stays on
#: the synchronous path on purpose (async remains for video and audio), so a call has to
#: finish inside API Gateway's ~29 s integration timeout AND inside the calling node's
#: Lambda timeout, which the node middleware cuts short at 8 s remaining.
#:
#: MEASURED end to end against a deployed 4096 MB inference function (≈2 vCPU), embedding
#: real 1920x1080 frames through this geometry:
#:
#:     16 frames →  5.0 s      48 frames → 13.4 s
#:     32 frames →  9.0 s      64 frames → 18.0 s
#:    256 frames → 75 s        (~0.28 s/frame, linear)
#:
#: At 256 the inference SUCCEEDS in ~75 s and every caller has already given up: the node
#: dies on its own 35 s timeout and the gateway would have closed at 29 s. That is what a
#: cap mirroring the route's item limit bought — a number that was valid for the route and
#: impossible for the transport, with the failure appearing as a node timeout rather than
#: as anything naming the batch size.
#:
#: 48 leaves roughly twice the headroom it needs (13.4 s against a ~27 s usable budget),
#: which absorbs a cold start, the model download on a fresh sandbox, and per-frame
#: variance. Raising it is a measurement, not a preference.
#:
#: Calibration-neutral: embeddings are per-frame and independent, so batching changes
#: throughput and nothing about the distances. Only the geometry and the grid are
#: calibration.
MAX_EMBED_BATCH = 48

# -----------------------------------------------------------------------------
# Preprocessing — the other half of the geometry calibration
# -----------------------------------------------------------------------------
# `EMBED_GEOMETRY` above names the geometry; these are the numbers that DEFINE it.
# Every value here is transcribed from the reference implementation
# (`states/run_dino_v2_model/lambda_function.py::_preprocess_frame` and
# `::_analyze_frame`, Media2Cloud shot-segmentation alpha.20260807c), not chosen.
#
# They live beside the thresholds rather than in the inference container because the
# thresholds were measured through THIS preprocessing. Two of them — the pad colour and
# the resampling filter — are the ones with no observable symptom when wrong: the
# embeddings still come out 384-dimensional and plausible, and every distance in this
# module is quietly measured against a different distribution than it was calibrated on.

#: Model input side length. DINOv2 ViT-S/14 with registers, `[batch, 3, 224, 224]`.
DINO_INPUT_SIZE = 224

#: Letterbox pad colour. BLACK, and load-bearing: the reference pads with (0, 0, 0), so
#: any other fill shifts the normalized tensor everywhere the image does not cover.
LETTERBOX_PAD_RGB = (0, 0, 0)

#: Resampling filter name, resolved against `PIL.Image` by the consumer. LANCZOS in the
#: reference. A cheaper filter (BILINEAR, NEAREST) changes pixel values and therefore
#: embedding values, with no error and no visible defect at this size.
EMBED_RESAMPLE_FILTER = "LANCZOS"

#: ImageNet normalization, applied after scaling to 0..1. Standard values, restated here
#: so the preprocessing is readable in one place rather than half here and half in a
#: container.
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)

#: Frames per ONNX Runtime `session.run` call. The reference chunks at 16 regardless of
#: how many frames it was given; `MAX_EMBED_BATCH` is the REQUEST cap, this is the
#: TENSOR cap. A single 256-frame tensor is ~154 MB of float32 before activations, so
#: the split is what keeps a full window inside the function's memory.
EMBED_SUBBATCH = 16

# Black-frame detection. All three conditions must hold, which is what stops a title
# card on black from being called black.
#: Luma fraction (0..1) below which a pixel counts as dark.
BLACK_PIXEL_THRESHOLD = 0.04
#: Percentage of pixels that must be dark.
BLACK_COVERAGE_PCT = 99.5
#: Luma histogram entropy below which the frame is featureless.
BLACK_ENTROPY_MAX = 0.20
#: Brightest single pixel (0..255) allowed. This is the condition that rejects a title
#: card: text on black passes coverage and fails here.
BLACK_MAX_BRIGHT_PIXEL = 30.0

#: Rec.709 luma weights, for both black detection and the entropy the sync-pop/flash
#: distinction uses. Rec.709 because the proxies are HD.
LUMA_WEIGHTS_RGB = (0.2126, 0.7152, 0.0722)

SHOT_TYPE_CONTENT = "content"
SHOT_TYPE_BLACK = "black"
SHOT_TYPE_STATIC = "static"

#: The lane's closed vocabulary. Mirrors ``SHOT_TYPES`` in the schema type seeder — a
#: parity test holds them equal. Duplicated because a Lambda cannot import
#: ``backend/src/schema``, and the alternative (an open string) would let a node write a
#: value the lane's hard ``enum`` rejects.
SHOT_TYPES: tuple[str, ...] = (SHOT_TYPE_CONTENT, SHOT_TYPE_BLACK, SHOT_TYPE_STATIC)


# =============================================================================
# Vector maths
# =============================================================================


def cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine distance (``1 - cosine similarity``) between two vectors.

    Clamped to ``[0.0, 2.0]``. Floating-point error can push a similarity a hair above
    1.0 for identical vectors, which yields a small NEGATIVE distance — and a negative
    distance silently passes every ``< threshold`` test in this module, so two identical
    frames would read as "definitely the same shot" for the right reason and as a valid
    number for the wrong one.

    Raises:
        ValueError: On a length mismatch, or on a zero-magnitude vector. Both are
            refused rather than defaulted: a zero vector has no direction, so any
            distance reported for it is invented, and returning 0.0 would merge every
            frame it touches into one shot while returning 1.0 would cut at every one.
    """
    if len(a) != len(b):
        raise ValueError(f"cosine_distance needs equal lengths, got {len(a)} and {len(b)}")
    if not a:
        raise ValueError("cosine_distance needs non-empty vectors")
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        raise ValueError(
            "cosine_distance received a zero-magnitude vector, which has no direction. "
            "Any distance reported for it would be invented."
        )
    similarity = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    return max(0.0, min(2.0, 1.0 - similarity))


def mean_vector(vectors: Sequence[Sequence[float]]) -> list[float]:
    """Element-wise mean — the centroid embedding of a shot.

    Not normalised. :func:`cosine_distance` normalises at comparison time, so
    normalising here would be a second place the magnitude is decided, and a caller
    storing the centroid in a vector index wants the value the index's own metric
    expects rather than one this module pre-conditioned.

    Raises:
        ValueError: On an empty set, or on ragged lengths. A ragged mean would silently
            produce a vector of the SHORTEST length and compare wrongly against every
            full-width vector thereafter.
    """
    if not vectors:
        raise ValueError("mean_vector needs at least one vector")
    width = len(vectors[0])
    if width == 0:
        raise ValueError("mean_vector needs non-empty vectors")
    for index, vector in enumerate(vectors):
        if len(vector) != width:
            raise ValueError(
                f"mean_vector received ragged vectors: index {index} has {len(vector)} "
                f"dimensions, expected {width}"
            )
    return [sum(v[i] for v in vectors) / len(vectors) for i in range(width)]


def consecutive_distances(embeddings: Sequence[Sequence[float]]) -> list[float]:
    """Cosine distance between each consecutive pair.

    Returns ``len(embeddings) - 1`` values, so index ``i`` is the distance across the
    boundary BETWEEN frame ``i`` and frame ``i + 1``. That off-by-one is the whole
    indexing convention of this module and every function below assumes it.
    """
    if len(embeddings) < 2:
        return []
    return [cosine_distance(embeddings[i], embeddings[i + 1]) for i in range(len(embeddings) - 1)]


# =============================================================================
# Boundary detection
# =============================================================================


def absorb_peaks(distances: Sequence[float], threshold: float = COSDIST_THRESHOLD) -> list[int]:
    """Reduce each RUN of over-threshold pairs to exactly one boundary.

    Peak absorption, and the reason it exists: a real cut usually raises the distance
    for two or three consecutive pairs (the frames either side of the cut are both
    transitional), so taking every over-threshold pair as a boundary produces a cluster
    of 1-frame shots at every cut. Absorbing a run to its single maximum yields one
    boundary per cut, which is what makes the gap guarantee in
    :func:`shots_from_boundaries` expressible at all.

    Returns:
        Boundary indices into ``distances``. A boundary at ``i`` means the cut falls
        between frame ``i`` and frame ``i + 1``. Sorted, unique, ascending.
    """
    boundaries: list[int] = []
    run_start: int | None = None
    for index, distance in enumerate(distances):
        if distance > threshold:
            if run_start is None:
                run_start = index
            continue
        if run_start is not None:
            boundaries.append(_peak_of(distances, run_start, index))
            run_start = None
    if run_start is not None:
        boundaries.append(_peak_of(distances, run_start, len(distances)))
    return boundaries


def _peak_of(distances: Sequence[float], start: int, stop: int) -> int:
    """Index of the maximum in ``distances[start:stop]``, earliest on a tie.

    Earliest rather than latest so a run's boundary is deterministic — a tie broken by
    iteration order would make the same input produce different shots on a rerun, which
    would show up as a lane that changes when nothing did.
    """
    best = start
    for index in range(start + 1, stop):
        if distances[index] > distances[best]:
            best = index
    return best


def zoom_regions(
    distances: Sequence[float], threshold: float = COSDIST_THRESHOLD
) -> list[tuple[int, int]]:
    """Coarse-grid index ranges that need frame-accurate re-extraction.

    The adaptive zoom-in, and where the cost saving comes from: only the
    neighbourhood of a candidate boundary is re-extracted at full rate.

    Each region is ``(first_frame_index, last_frame_index)`` INCLUSIVE in coarse-frame
    terms, widened by one frame either side of the over-threshold pair — the true cut is
    somewhere inside the coarse interval, and a region that stopped at the pair itself
    would exclude the frames the refined search has to look at.

    Overlapping and adjacent regions are merged, so a burst of activity is re-extracted
    once rather than N times with overlaps that would embed the same frames repeatedly.
    """
    raw: list[tuple[int, int]] = []
    for index, distance in enumerate(distances):
        if distance > threshold:
            raw.append((max(0, index - 1), index + 2))
    if not raw:
        return []
    merged: list[tuple[int, int]] = [raw[0]]
    for start, stop in raw[1:]:
        last_start, last_stop = merged[-1]
        if start <= last_stop:
            merged[-1] = (last_start, max(last_stop, stop))
        else:
            merged.append((start, stop))
    return merged


@dataclass
class Shot:
    """One detected shot, in FRAME terms plus the timebase needed to write the lane.

    Frames are the primary representation, not seconds. The gap guarantee
    (``shot[n+1].start_frame - shot[n].end_frame == 1``) is only expressible on integers,
    and a rate like 30000/1001 makes any seconds-based equivalent a rounding argument.
    """

    index: int
    start_frame: int
    end_frame: int
    shot_type: str = SHOT_TYPE_CONTENT
    sync_pop: bool = False
    flash_frame: bool = False
    recurrence_group: str | None = None
    centroid: list[float] = field(default_factory=list)

    @property
    def frame_count(self) -> int:
        """Inclusive frame count."""
        return self.end_frame - self.start_frame + 1

    def duration_seconds(self, fps: float) -> float:
        """Duration at ``fps``.

        Raises:
            ValueError: On a non-positive rate — a zero rate would make every shot
                infinitely long and pass every minimum-duration test.
        """
        if fps <= 0:
            raise ValueError(f"fps must be positive, got {fps}")
        return self.frame_count / fps


def shots_from_boundaries(
    boundaries: Sequence[int], total_frames: int, *, frame_offset: int = 0
) -> list[Shot]:
    """Turn boundary indices into contiguous shots with NO gaps and NO overlaps.

    The invariant ``shot[n+1].start_frame - shot[n].end_frame == 1`` holds **by
    construction** here rather than being checked afterwards: each shot ends at the
    boundary frame and the next begins at the following frame. That matters because the
    lane cannot represent a gap — a timeline with holes in its shot lane is not a
    partition of the asset, and every consumer (dense-skip, containment) assumes it is.

    Args:
        boundaries: Indices from :func:`absorb_peaks`; a boundary at ``i`` cuts between
            frame ``i`` and ``i + 1``.
        total_frames: How many frames the sequence covers.
        frame_offset: Frame number of the first frame, for a window that does not start
            at zero.

    Raises:
        ValueError: On a non-positive frame count, or a boundary outside the sequence.
            A boundary at or past the last frame would produce a zero- or
            negative-length final shot, which every consumer would read as a gap.
    """
    if total_frames <= 0:
        raise ValueError(f"total_frames must be positive, got {total_frames}")
    for boundary in boundaries:
        if boundary < 0 or boundary >= total_frames - 1:
            raise ValueError(
                f"boundary {boundary} is outside the sequence: with {total_frames} "
                f"frames a boundary must be in [0, {total_frames - 2}]"
            )

    cuts = sorted(set(boundaries))
    shots: list[Shot] = []
    start = 0
    for cut in cuts:
        shots.append(
            Shot(
                index=len(shots),
                start_frame=frame_offset + start,
                end_frame=frame_offset + cut,
            )
        )
        start = cut + 1
    shots.append(
        Shot(
            index=len(shots),
            start_frame=frame_offset + start,
            end_frame=frame_offset + total_frames - 1,
        )
    )
    return shots


def assert_no_gaps(shots: Sequence[Shot]) -> None:
    """Verify the gap guarantee on a shot list.

    :func:`shots_from_boundaries` establishes it by construction, but reconcile
    (splitting, merging) can break it, so this is the check that runs AFTER those. It
    raises rather than repairing: a gap means one of the passes has a bug, and quietly
    closing it would hide that while writing a lane whose boundaries nobody derived.

    Raises:
        ValueError: On a gap, an overlap, an inverted shot, or a non-monotonic sequence.
    """
    for shot in shots:
        if shot.end_frame < shot.start_frame:
            raise ValueError(f"shot {shot.index} is inverted: {shot.start_frame}..{shot.end_frame}")
    for previous, current in pairwise(shots):
        delta = current.start_frame - previous.end_frame
        if delta != 1:
            raise ValueError(
                f"shot {previous.index} ends at {previous.end_frame} and shot "
                f"{current.index} starts at {current.start_frame} (delta {delta}, "
                "expected 1). The lane cannot represent a gap or an overlap: every "
                "consumer treats the shot lane as a partition of the asset."
            )


# =============================================================================
# Single-frame anomaly healing
# =============================================================================


@dataclass(frozen=True)
class Anomaly:
    """A single-frame artefact that was isolated and merged back.

    ``kind`` is ``"sync_pop"`` or ``"flash_frame"``. Recorded rather than discarded
    because it is exactly the broadcast knowledge the port exists for: a sync pop marks a
    reel head, and a flash frame marks lightning or a glitch. Both are worth knowing and
    neither is a cut.
    """

    frame: int
    kind: str


def heal_anomalies(
    distances: Sequence[float],
    *,
    luma_entropy: Sequence[float] | None = None,
    threshold: float = SYNC_POP_THRESHOLD,
    entropy_max: float = SYNC_POP_ENTROPY_MAX,
) -> tuple[list[int], list[Anomaly]]:
    """Find single-frame anomalies and report the boundaries that should be DROPPED.

    The pattern: frame ``n`` differs from both its neighbours, but the neighbours are
    similar to EACH OTHER (below ``threshold``). That is one odd frame in a continuous
    shot, not two cuts a frame apart — and treating it as two cuts is what produces a
    one-frame shot at every sync pop in a broadcast.

    The neighbour-to-neighbour comparison is the load-bearing part. Without it, a genuine
    one-frame shot (rare, but a slate flash is real) is indistinguishable from an
    artefact. With it, the question becomes "does the shot continue across this frame",
    which is answerable.

    Args:
        distances: Consecutive distances, same convention as elsewhere.
        luma_entropy: Per-frame luma entropy, used ONLY to name the anomaly. Absent
            means every anomaly is reported as a flash frame — the honest default,
            because "sync pop" is the stronger claim (it asserts the frame is
            monochrome-solid) and a caller with no entropy has not measured that.
        threshold: Neighbour-similarity ceiling.
        entropy_max: Entropy below which the frame is monochrome-solid.

    Returns:
        ``(boundary_indices_to_drop, anomalies)``. The caller removes those indices from
        its boundary list; this function deliberately does not mutate anything, so the
        decision and its evidence stay separable.
    """
    drops: list[int] = []
    anomalies: list[Anomaly] = []
    # An anomaly needs a distance on BOTH sides, so the first and last frames of the
    # sequence cannot be one — there is nothing to compare across.
    for i in range(len(distances) - 1):
        before = distances[i]
        after = distances[i + 1]
        if before <= threshold or after <= threshold:
            continue
        frame = i + 1
        # Do the neighbours continue the same shot across the odd frame? Approximated by
        # the SMALLER of the two crossing distances rather than by embedding the
        # neighbours against each other, because this module never holds the embeddings —
        # and the approximation is conservative in the safe direction: it heals only when
        # both crossings are large, which is the shape an artefact makes.
        if _neighbours_continue(distances, i, threshold):
            drops.extend((i, i + 1))
            kind = "flash_frame"
            if luma_entropy is not None and frame < len(luma_entropy):
                if luma_entropy[frame] < entropy_max:
                    kind = "sync_pop"
            anomalies.append(Anomaly(frame=frame, kind=kind))
    return sorted(set(drops)), anomalies


def _neighbours_continue(distances: Sequence[float], index: int, threshold: float) -> bool:
    """Whether the frames either side of an odd frame look like one continuous shot.

    Uses the pair BEYOND the anomaly when there is one: if frame n is odd, then
    ``distances[index - 1]`` (n-2 → n-1) and ``distances[index + 2]`` (n+1 → n+2) both
    being small says the surrounding material is stable, which is what makes the single
    frame an artefact rather than the start of new content.

    At a sequence edge, where one of those does not exist, the answer is NO. That is the
    conservative choice: healing an anomaly removes two boundaries, and doing it on one
    side's evidence at the very start or end of an asset is where a real opening slate
    would be silently absorbed.
    """
    left = distances[index - 1] if index - 1 >= 0 else None
    right = distances[index + 2] if index + 2 < len(distances) else None
    if left is None or right is None:
        return False
    return left <= threshold and right <= threshold


# =============================================================================
# Classification
# =============================================================================


def classify_shot(
    *,
    mean_luma: float | None = None,
    max_luma: float | None = None,
    internal_distance: float | None = None,
    black_luma_max: float = 16.0,
    static_distance_max: float = 0.01,
) -> str:
    """Classify a shot as ``content``, ``black`` or ``static``.

    Order matters and is not arbitrary. ``black`` is tested FIRST because a black run is
    also perfectly static, and reporting it as `static` would lose the one fact a
    consumer can act on unconditionally — there is nothing in a black frame to look at,
    so `face-plan`'s dense-skip can skip it outright, which is not true of a slate.

    ``static`` then catches SMPTE bars, slates, freeze frames and title cards: content
    that does not move. Distinguished from `content` because probing it densely spends a
    frame budget re-reading one image.

    Unknown measurements fall to ``content``. That is the safe direction: `content` is
    the type that gets the most attention downstream, so an unmeasured shot is examined
    rather than skipped. Falling to `black` would silently drop material.

    Args:
        mean_luma: Mean luma, 0-255.
        max_luma: Peak luma, 0-255. Required alongside ``mean_luma`` for the black test —
            a dark shot with a bright highlight (a night exterior with a streetlamp) has
            a low mean and is NOT black, and mean alone would classify it as such.
        internal_distance: Largest cosine distance between frames WITHIN the shot.
        black_luma_max: Luma ceiling for black.
        static_distance_max: Internal-distance ceiling for static.
    """
    if mean_luma is not None and max_luma is not None:
        if mean_luma <= black_luma_max and max_luma <= black_luma_max:
            return SHOT_TYPE_BLACK
    if internal_distance is not None and internal_distance <= static_distance_max:
        return SHOT_TYPE_STATIC
    return SHOT_TYPE_CONTENT


# =============================================================================
# Reconcile — fade splits, drift splits, noise merges
# =============================================================================


def reconcile_shots(
    shots: Sequence[Shot],
    *,
    fps: float,
    distances: Sequence[float] | None = None,
    min_duration: float = MIN_SHOT_DURATION,
    max_merge_duration: float = MAX_ADJACENT_MERGE_DURATION,
) -> list[Shot]:
    """Merge shots below ``min_duration`` into a neighbour, respecting the runaway guard.

    The merge is the noise pass: a sub-quarter-second shot is not usable by anything
    downstream, so it belongs to one of its neighbours. Which one is decided by the
    SMALLER crossing distance when distances are available — the neighbour it more
    resembles — and by the PRECEDING shot otherwise, because a deterministic tie-break
    matters more than a marginally better guess (an arrival-order tie-break would make
    the same asset produce different lanes on a rerun).

    ``max_merge_duration`` is the runaway guard, and it is doing real work: a
    chain of short shots across a commercial break would otherwise merge transitively
    into one arbitrarily long "shot" spanning unrelated content. When merging would
    exceed the guard, the short shot is KEPT rather than merged — a slightly-too-short
    shot is a much smaller lie than a 20-minute one.

    Re-indexes the survivors and re-checks the gap guarantee, so the result is a valid
    partition or an exception, never a quietly broken lane.
    """
    if not shots:
        return []
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps}")

    working = [
        Shot(
            index=s.index,
            start_frame=s.start_frame,
            end_frame=s.end_frame,
            shot_type=s.shot_type,
            sync_pop=s.sync_pop,
            flash_frame=s.flash_frame,
            recurrence_group=s.recurrence_group,
            centroid=list(s.centroid),
        )
        for s in shots
    ]

    changed = True
    while changed and len(working) > 1:
        changed = False
        for position, shot in enumerate(working):
            if shot.duration_seconds(fps) >= min_duration:
                continue
            target = _merge_target(working, position, distances, fps, max_merge_duration)
            if target is None:
                continue
            _absorb(working, position, target)
            changed = True
            break

    for new_index, shot in enumerate(working):
        shot.index = new_index
    assert_no_gaps(working)
    return working


def _merge_target(
    shots: Sequence[Shot],
    position: int,
    distances: Sequence[float] | None,
    fps: float,
    max_merge_duration: float,
) -> int | None:
    """Which neighbour absorbs the short shot at ``position``, or None to keep it."""
    candidates: list[int] = []
    if position > 0:
        candidates.append(position - 1)
    if position + 1 < len(shots):
        candidates.append(position + 1)
    allowed = [
        candidate
        for candidate in candidates
        if shots[candidate].duration_seconds(fps) + shots[position].duration_seconds(fps)
        <= max_merge_duration
    ]
    if not allowed:
        return None
    if len(allowed) == 1:
        return allowed[0]
    if distances is not None:
        before = _crossing(distances, shots[position].start_frame - 1)
        after = _crossing(distances, shots[position].end_frame)
        if before is not None and after is not None:
            return position - 1 if before <= after else position + 1
    # Deterministic fallback: the preceding shot. See the docstring on why determinism
    # beats a marginally better guess here.
    return position - 1


def _crossing(distances: Sequence[float], boundary_index: int) -> float | None:
    if boundary_index < 0 or boundary_index >= len(distances):
        return None
    return distances[boundary_index]


def _absorb(shots: list[Shot], position: int, target: int) -> None:
    """Fold the shot at ``position`` into ``target`` in place, preserving flags.

    The anomaly flags are OR-ed rather than taken from the survivor: a sync pop that was
    merged into its neighbour is still a fact about that stretch of the timeline, and
    dropping it would lose the one observation the healing pass exists to record.

    The absorbed shot's TYPE is not carried over — the survivor keeps its own. A one-frame
    black flash merged into a content shot does not make the content shot black.
    """
    victim = shots[position]
    keeper = shots[target]
    keeper.start_frame = min(keeper.start_frame, victim.start_frame)
    keeper.end_frame = max(keeper.end_frame, victim.end_frame)
    keeper.sync_pop = keeper.sync_pop or victim.sync_pop
    keeper.flash_frame = keeper.flash_frame or victim.flash_frame
    shots.pop(position)


def _windowed_drift_splits(
    distances: Sequence[float],
    *,
    fps: float,
    stride_seconds: float,
    threshold: float,
) -> list[int]:
    """The drift pass as it was before the port, for callers of the old signature.

    Sums adjacent distances over non-overlapping ``stride_seconds`` windows and reports
    each window's END index when the sum exceeds ``threshold``. Kept byte-for-byte
    because ``shot-detect`` 1.0.0 is pinned to it; why it over-cuts is in
    :func:`find_drift_splits`, and the fix is 1.1.0's, not a change under 1.0.0.
    """
    window = max(1, round(stride_seconds * fps))
    splits: list[int] = []
    start = 0
    while start < len(distances):
        stop = min(start + window, len(distances))
        if sum(distances[start:stop]) > threshold:
            splits.append(stop - 1)
        start = stop
    return splits


def find_drift_splits(
    embeddings: Sequence[Sequence[float]],
    *,
    fps: float,
    boundaries: Iterable[int] = (),
    distances: Sequence[float] | None = None,
    stride_seconds: float = DRIFT_STRIDE_SECONDS,
    threshold: float = DRIFT_SPLIT_THRESHOLD,
    min_duration_seconds: float = DRIFT_SPLIT_MIN_DURATION_SECONDS,
    min_side_seconds: float = DRIFT_SPLIT_MIN_SIDE_SECONDS,
) -> list[int]:
    """Boundaries a frame-to-frame detector cannot see: gradual drift (a dissolve).

    A RESCUE PASS, not a splitter. It runs over the segments the earlier passes already
    produced, considers only those longer than ``min_duration_seconds``, and splits each
    at a single point — then recurses on both halves. A programme with no false merges
    gets no splits from it at all, which is the expected outcome rather than a sign it is
    not working.

    **Previously this function did something else, and it was the single largest source
    of over-segmentation in the detector.** It accumulated the SUM of adjacent distances
    over non-overlapping one-second windows and emitted a boundary at every window end
    above the threshold, with no duration gate and no side guard. Three consequences, all
    measured against the reference pipeline on the same source files:

    * **Summing adjacent steps measures motion, not drift.** A camera pan that returns to
      where it started accumulates a large total across frames whose first and last are
      nearly identical. The reference measures ONE distance, from frame ``i`` to the frame
      a second later, which is zero for exactly that case.
    * **No duration gate meant it fired everywhere.** 1,053 splits on a 55-minute asset,
      809 of them at positions no peak had proposed. The visible signature was runs of
      consecutive one-second shots — seven in a row where the reference reports one shot.
    * **A boundary per window instead of one peak per segment** turns a single gradual
      transition into a chain of cuts.

    Together with the ``COSDIST_THRESHOLD`` transcription error this put the detector at
    1918 shots against the reference's 805 on one asset and 188 against 94 on another, at
    40% and 48% precision. Ported faithfully it fires ZERO times on both.

    Args:
        embeddings: The full ordered coarse sequence. Needed because the drift distance is
            measured across a stride, which adjacent-pair distances cannot express.
        fps: Rate of the COARSE sequence, which is what every seconds-valued argument here
            is interpreted against.
        boundaries: Boundaries established by the earlier passes. They define the segments
            this pass is allowed to split INSIDE; without them it would measure drift
            across real cuts and split at every one of them again.
        distances: Adjacent-pair distances, recomputed when absent. Used to place the cut
            at the sharpest single step inside the peak's span, which is the best
            frame-accurate estimate of a gradual transition's midpoint.

    Returns:
        Boundary indices, sorted ascending. Index ``i`` means the cut falls between frame
        ``i`` and ``i + 1`` — the same convention as every other pass.
    """
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps}")
    # A caller written against the pre-port signature passes DISTANCES here, a flat
    # sequence of floats. That caller is `shot-detect` 1.0.0, which is published and
    # still runs wherever an older template pinned it, and this layer ships to every
    # node at once. Raising here, as this function did when it was ported, made 1.0.0
    # fail with a TypeError on its first invocation after a layer rebuild, with no node
    # version to attribute the change to. So that signature keeps its old behaviour,
    # exactly, and the new one is reached by passing embeddings, which only
    # `shot-detect` 1.1.0 and later do.
    if len(embeddings) and isinstance(embeddings[0], (int, float)):
        return _windowed_drift_splits(
            [float(d) for d in embeddings],
            fps=fps,
            stride_seconds=stride_seconds,
            threshold=threshold,
        )
    count = len(embeddings)
    if count < 2:
        return []
    if distances is None:
        distances = consecutive_distances(embeddings)

    stride = max(1, round(stride_seconds * fps))
    min_frames = min_duration_seconds * fps
    min_side = min_side_seconds * fps

    # The segments the earlier passes left. A segment is an inclusive frame range.
    edges = sorted({b for b in boundaries if 0 <= b < count - 1})
    pending: list[tuple[int, int]] = []
    cursor = 0
    for edge in edges:
        pending.append((cursor, edge))
        cursor = edge + 1
    pending.append((cursor, count - 1))

    splits: list[int] = []
    while pending:
        low, high = pending.pop()
        if high - low + 1 < min_frames:
            continue

        # The peak 1-second-stride distance inside this segment.
        peak, peak_at = -1.0, None
        for index in range(low, high - stride + 1):
            partner = index + stride
            if partner > high:
                break
            distance = cosine_distance(embeddings[index], embeddings[partner])
            if distance > peak:
                peak, peak_at = distance, index
        if peak_at is None or peak <= threshold:
            continue

        # Cut at the sharpest adjacent step inside the peak's span, subject to the side
        # guard. A span whose every candidate would leave a sliver is skipped rather than
        # split badly: the segment stays whole and the drift goes unreported, which is the
        # conservative direction for a pass that ADDS boundaries.
        step, step_at = -1.0, None
        for index in range(peak_at, min(peak_at + stride, high)):
            if index - low + 1 < min_side or high - index < min_side:
                continue
            if index >= len(distances):
                break
            if distances[index] > step:
                step, step_at = distances[index], index
        if step_at is None:
            continue

        splits.append(step_at)
        pending.append((low, step_at))
        pending.append((step_at + 1, high))

    return sorted(set(splits))


def find_fade_splits(
    distances: Sequence[float], *, threshold: float = FADE_SPLIT_THRESHOLD
) -> list[int]:
    """Boundaries where the distance is large enough to be a hard fade, not a cut.

    Reported separately from :func:`absorb_peaks` even though every fade also exceeds the
    cut threshold, because a fade is NOT absorbed into a run: the frames through a fade
    are all mutually distant, so peak absorption would collapse a two-second fade to one
    boundary in its middle. Each over-fade pair is its own split.
    """
    return [index for index, distance in enumerate(distances) if distance > threshold]


# =============================================================================
# Recurrence grouping
# =============================================================================


def group_recurrences(
    shots: Sequence[Shot],
    *,
    similarity_threshold: float = COSDIST_THRESHOLD,
    min_count: int = MIN_RECURRENCE_COUNT,
) -> dict[int, str]:
    """Group shots that RECUR across the asset — every return to the anchor desk.

    Greedy single-link grouping on centroid distance, which is the right shape for this
    problem: the question is "have we seen this framing before", and a shot either
    matches an established group's representative or starts a new one. Full
    agglomerative clustering would let two groups merge through a chain of
    marginally-similar intermediates, which on a programme with a gradual lighting change
    across it would fold the anchor desk and the studio wide into one group.

    ``min_count`` is applied AFTER grouping, so a pair that matched but never recurred a
    third time gets no group id at all rather than a group of two. Two similar shots are
    a coincidence.

    Returns:
        ``{shot.index: group_id}`` for shots in a group of at least ``min_count``. Shots
        with no centroid, and ungrouped shots, are simply absent — absent, not ``None``,
        so a caller writing the lane omits the field rather than writing an empty value.
    """
    representatives: list[tuple[list[float], list[int]]] = []
    for shot in shots:
        if not shot.centroid:
            continue
        placed = False
        for centroid, members in representatives:
            if cosine_distance(shot.centroid, centroid) <= similarity_threshold:
                members.append(shot.index)
                placed = True
                break
        if not placed:
            representatives.append((list(shot.centroid), [shot.index]))

    groups: dict[int, str] = {}
    group_number = 0
    for _centroid, members in representatives:
        if len(members) < min_count:
            continue
        group_number += 1
        group_id = f"rg{group_number:03d}"
        for member in members:
            groups[member] = group_id
    return groups


# =============================================================================
# Planning
# =============================================================================


def plan_embed_batches(
    frame_ids: Sequence[str], *, max_batch: int = MAX_EMBED_BATCH
) -> list[list[str]]:
    """Split a frame list into embed batches at or below the route's published cap.

    Windowing here rather than letting the route reject an over-cap call: the cap is a
    published catalog fact, and discovering it by 413 costs a round trip and puts an
    error in the log for something the caller could have known.

    Batches are contiguous and in order, which the distance computation depends on — the
    consecutive-pair convention only holds if the frames arrive in sequence.

    Raises:
        ValueError: On a non-positive cap. A zero cap would loop forever producing empty
            batches rather than failing.
    """
    if max_batch <= 0:
        raise ValueError(f"max_batch must be positive, got {max_batch}")
    return [
        list(frame_ids[start : start + max_batch]) for start in range(0, len(frame_ids), max_batch)
    ]


def grid_is_calibrated(extracted_fps: float, *, coarse_fps: int = COARSE_FPS) -> bool:
    """Whether a frame set sampled at ``extracted_fps`` can carry the calibrated grid.

    Every threshold in this module was measured on pairs of frames **0.25 s apart**
    (:data:`COARSE_FPS` = 4). A sparser frame set does not make the algorithm fail — it
    makes it over-cut, because the same threshold is now being applied to four times as
    much content change per pair. There is no error and no symptom in the output; the
    shots just come out wrong, in the direction of too many.

    This exists because the constraint is REAL in this repo and not hypothetical: the
    managed ``mediaconvert-submit`` frame-sequence output takes an integer
    ``frame_interval_seconds`` with a **minimum of 1**, so that path tops out at 1 fps and
    cannot produce a 4 fps grid at all. A caller that only has 1 fps frames has to decide
    deliberately whether to proceed, which is what :func:`assert_grid_calibrated` makes
    them do.

    **The constraint is no longer unavoidable.** The ``extract-frames`` node runs ffmpeg
    from the ``ffmpeg-python`` layer and takes a FRACTIONAL rate, so a pipeline built on it
    (``shot-detection-pipeline`` 1.1.0 and later) passes this check rather than waiving it.
    The gate stays because the managed path still exists and 1.0.0 still uses it — and
    because the failure it guards is silent, which is exactly the kind that needs a gate
    even after the common case is fixed.
    """
    if extracted_fps <= 0:
        raise ValueError(f"extracted_fps must be positive, got {extracted_fps}")
    return extracted_fps >= coarse_fps


def assert_grid_calibrated(
    extracted_fps: float, *, coarse_fps: int = COARSE_FPS, acknowledged: bool = False
) -> None:
    """Refuse an uncalibrated grid unless the caller has explicitly acknowledged it.

    An escape hatch rather than a hard gate, and the difference from
    :func:`embed_request_options` is deliberate. Geometry has an alternative — every
    caller can send ``letterbox`` — so refusing outright costs nothing. Frame density does
    NOT: this repo's only managed extraction path floors at 1 fps, so a hard refusal would
    make shot detection unreachable rather than merely uncalibrated.

    So the de-calibration is available and has to be ASKED FOR. That turns a silent wrong
    answer into a recorded decision, which is the most this module can do about a
    constraint it does not control.

    Raises:
        ValueError: When the grid is coarser than the calibration and ``acknowledged`` is
            false.
    """
    if grid_is_calibrated(extracted_fps, coarse_fps=coarse_fps) or acknowledged:
        return
    raise ValueError(
        f"frames sampled at {extracted_fps} fps cannot carry the grid every threshold in "
        f"this module was calibrated on ({coarse_fps} fps). The algorithm will OVER-CUT: "
        "the same cosine threshold is being applied to more content change per pair, with "
        "no error and no symptom in the output. This repo's managed frame-sequence output "
        "floors at 1 fps, so if that is the only extraction available, pass the "
        "acknowledgement explicitly and record that the shot boundaries are uncalibrated."
    )


def coarse_frame_stride(source_fps: float, *, coarse_fps: int = COARSE_FPS) -> int:
    """How many source frames to skip between coarse-grid samples.

    Returns at least 1: a source slower than the coarse grid (a 1 fps timelapse) is
    sampled at its own rate rather than at a fractional stride, which would either
    duplicate frames or skip backwards.

    Raises:
        ValueError: On a non-positive rate.
    """
    if source_fps <= 0:
        raise ValueError(f"source_fps must be positive, got {source_fps}")
    if coarse_fps <= 0:
        raise ValueError(f"coarse_fps must be positive, got {coarse_fps}")
    return max(1, round(source_fps / coarse_fps))


def embed_request_options(*, geometry: str = EMBED_GEOMETRY) -> dict[str, Any]:
    """The `options` block every shot embed call must send.

    A function rather than a constant so the geometry cannot be edited in one node and
    not another, and so the refusal below has somewhere to live.

    Raises:
        ValueError: On any geometry other than the calibrated one. The Models Service
            ACCEPTS `crop` and `squeeze` (it warns and proceeds, because a caller may be
            embedding for something other than shot comparison), so this is the only
            place that can stop a shot pipeline from silently de-calibrating every
            threshold in this module.
    """
    if geometry != EMBED_GEOMETRY:
        raise ValueError(
            f"shot embedding requires geometry {EMBED_GEOMETRY!r}, got {geometry!r}. "
            "Every distance threshold in this module was measured on it, and another "
            "geometry produces valid-looking embeddings that de-calibrate all of them "
            "with no observable symptom."
        )
    return {"geometry": geometry}
