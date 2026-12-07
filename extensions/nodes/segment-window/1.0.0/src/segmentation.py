"""Turn pyannote segmentation logits into a speech and overlap timeline.

The model (`pyannote-segmentation-3-0-onnx`) emits, per frame, a distribution over
SEVEN powerset classes rather than a per-speaker probability:

    0  (silence)      3  (C,)        5  (A, C)
    1  (A,)           4  (A, B)      6  (B, C)
    2  (B,)

That shape is the model's contract, confirmed two ways: the pinned ONNX graph's output
signature is ``logits [batch, num_frames, 7]``, and the model's own ``config.json``
``id2label`` names the classes ``NO_SPEAKER``, ``SPEAKER_1..3``,
``SPEAKERS_1_AND_2``, ``SPEAKERS_1_AND_3``, ``SPEAKERS_2_AND_3`` — matching
:data:`POWERSET` element for element. Powerset means overlap is a CLASS, not a
threshold decision, which is why ``max_speakers_per_frame: 2`` is a property of the
label set rather than a knob.

WHAT THIS MODULE DOES NOT PRODUCE, AND WHY THAT IS THE WHOLE POINT
-----------------------------------------------------------------
It does **not** produce per-speaker turns, and an earlier revision of this file that
did was wrong. m2cv6 runs the segmentation as a SLIDING WINDOW — its bundled
``pyannote_community-1/pipeline_config.json`` sets ``duration: 10.0`` and
``step: 1.0`` — and the local speaker indices A/B/C are scoped to **one window**. The
model has no notion of identity, only of concurrency, so window 7's "speaker 1" and
window 8's "speaker 1" are unrelated. Deriving turns across a concatenated logit
array therefore merges different people into one turn, silently.

What IS well defined across windows is the **number** of concurrent speakers, because
that is a function of the class alone: ``[0, 1, 1, 1, 2, 2, 2]``. Permuting which
local speaker is which cannot change it. So this module aggregates windows into two
permutation-invariant timelines —

* **speech**: at least one speaker active,
* **overlap**: at least two,

— and speaker identity is decided later and elsewhere, by voiceprint clustering over
whole sentences (see `cluster-speakers`; m2cv6's clustering unit is the sentence, which
its ``floor(263 * 0.03) = 7`` trimmed outliers over ``num_sentences: 263`` pins
exactly). That division is not a simplification. It is the reason the local labels can
be per-window without harm.

The durations applied here are m2cv6's ``vad_cfg``, and the name is a hint that has
turned out to be accurate: they are voice-activity parameters over a speech timeline,
not turn-segmentation parameters.

Pure functions over plain lists — no onnxruntime, no numpy, no I/O — so the decoding
rules are testable without the model.

**Where the speech/silence decision is actually made.** Not here. This module shapes a
timeline it is HANDED — ``runs_to_counts`` and ``counts_to_regions`` take per-frame speaker
COUNTS and apply the duration rules. The frame decision belongs to the serving image,
``extensions/images/onnx-audio-inference/1.0.0/src/handler.py``, which softmaxes the 7
powerset classes, collapses them into 3 marginal speaker-count probabilities
(``by_count[:, :, count] += probabilities[..., class_index]``), averages those across the
overlapping sliding windows, and argmaxes over the 3 counts. A frame no window covered is
forced to silence.

This module used to carry a ``decode_frames`` that argmaxed the 7-class powerset directly.
It was called from nothing but its own test, and it is **not the same rule**: a frame with
``P(silence) = 0.30`` against three single-speaker classes at 0.20 each is silence under a
powerset argmax and speech under the shipped marginal-count argmax, because 0.60 > 0.30. So
the shipped path is systematically more speech-permissive than the function that documented
it, and its docstring additionally pointed readers at a ``class_probabilities`` that has
never existed in this repository. It was deleted rather than corrected: it had already been
read as authoritative and reasoned from — ``feature-parity-gaps.md`` concluded "there is no
activation threshold to raise" by inspecting it — and dead code that describes a rule the
system does not use is worse than no code at all.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "NUM_CLASSES",
    "POWERSET",
    "Region",
    "SPEAKER_COUNTS",
    "SegmentConfig",
    "counts_to_regions",
    "runs_to_counts",
]

#: Class index -> the set of locally-active speakers. pyannote's community-1 /
#: segmentation-3.0 powerset for 3 speakers with at most 2 concurrent.
POWERSET: tuple[frozenset[int], ...] = (
    frozenset(),  # 0 silence          NO_SPEAKER
    frozenset({0}),  # 1 A             SPEAKER_1
    frozenset({1}),  # 2 B             SPEAKER_2
    frozenset({2}),  # 3 C             SPEAKER_3
    frozenset({0, 1}),  # 4 A+B        SPEAKERS_1_AND_2
    frozenset({0, 2}),  # 5 A+C        SPEAKERS_1_AND_3
    frozenset({1, 2}),  # 6 B+C        SPEAKERS_2_AND_3
)

NUM_CLASSES: int = len(POWERSET)

#: Concurrent speaker count per class. DERIVED from :data:`POWERSET` rather than
#: written out, so the two cannot disagree. This is the permutation-invariant quantity
#: the whole module rests on: ``(0, 1, 1, 1, 2, 2, 2)``.
SPEAKER_COUNTS: tuple[int, ...] = tuple(len(s) for s in POWERSET)

#: The largest count the label set can express. Two, and that is a ceiling on what can
#: be OBSERVED, not on what is true — three people talking at once is reported as two.
MAX_CONCURRENT: int = max(SPEAKER_COUNTS)


@dataclass(frozen=True)
class SegmentConfig:
    """m2cv6's ``vad_cfg`` durations, field-for-field.

    Defaults are the values a real execution recorded, so an unconfigured call
    reproduces the external workflow.
    """

    #: Seconds of audio each output frame covers. ``270 / 16000``, from the model's own
    #: pinned ``preprocessor_config.json`` (``offset: 990``, ``step: 270``) and
    #: verified against the graph at nine input lengths. The serving image reports it
    #: per response; this default is the fallback.
    frame_duration: float = 0.016875
    #: A speech run shorter than this is not speech. Guards against single-frame
    #: flickers becoming regions, each of which would otherwise cost an embedding.
    min_speech_duration_sec: float = 0.5
    #: A silence shorter than this does not end a region — it is a breath, not a
    #: boundary. Without it a normal sentence fragments into several regions.
    min_silence_duration_sec: float = 0.3
    #: Two regions closer than this are merged into one. Coarser than min_silence on
    #: purpose: that closes a gap inside a region, this joins adjacent regions.
    speech_group_max_gap_sec: float = 1.0

    def __post_init__(self) -> None:
        if self.frame_duration <= 0:
            raise ValueError("frame_duration must be positive")
        for name in (
            "min_speech_duration_sec",
            "min_silence_duration_sec",
            "speech_group_max_gap_sec",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")


@dataclass(frozen=True)
class Region:
    """A contiguous span of the asset's timeline, in seconds.

    ``kind`` is ``"speech"`` or ``"overlap"``. An overlap region is always inside a
    speech region — two speakers active implies at least one — so the two lists are
    not disjoint, and that is deliberate: the embedding step wants speech spans MINUS
    overlap spans (m2cv6's ``embedding.exclude_overlap: true``), which needs both.
    """

    start: float
    end: float
    kind: str = "speech"

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def _shape_runs(flags: Sequence[bool], cfg: SegmentConfig) -> list[tuple[int, int]]:
    """Contiguous true-runs, gap-closed, flicker-dropped, then merged.

    Order matters and each step earns its place:

    1. Collect contiguous runs.
    2. Close gaps under ``min_silence_duration_sec`` — a breath is not a boundary.
    3. Drop runs under ``min_speech_duration_sec`` — a flicker is not speech. AFTER
       gap-closing, so two halves of one word split by a 100 ms gap are joined and
       kept rather than dropped twice.
    4. Merge runs within ``speech_group_max_gap_sec``.
    """
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, flag in enumerate(flags):
        if flag:
            if start is None:
                start = i
        elif start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(flags)))

    fd = cfg.frame_duration

    closed: list[tuple[int, int]] = []
    for run in runs:
        if closed and (run[0] - closed[-1][1]) * fd < cfg.min_silence_duration_sec:
            closed[-1] = (closed[-1][0], run[1])
        else:
            closed.append(run)

    kept = [r for r in closed if (r[1] - r[0]) * fd >= cfg.min_speech_duration_sec]

    merged: list[tuple[int, int]] = []
    for run in kept:
        if merged and (run[0] - merged[-1][1]) * fd <= cfg.speech_group_max_gap_sec:
            merged[-1] = (merged[-1][0], run[1])
        else:
            merged.append(run)
    return merged


def merge_chunk_regions(
    chunks: Sequence[tuple[float, Sequence[Region]]], cfg: SegmentConfig
) -> list[Region]:
    """Rebase each chunk's regions to asset time and group ACROSS the chunk boundaries.

    The regions arrive in chunk-local time, already shaped by the vad_cfg floors inside their
    own chunk — which is exactly where m2cv6 applies them, in the VAD Lambda per
    ``Map VAD processing`` iteration.

    What a per-chunk pass CANNOT do is join two regions that a chunk boundary falls between.
    Two regions 0.4 s apart are one speech group; if a 720-second boundary lands in that gap,
    every consumer downstream sees a speaker turn the audio does not contain. So the group
    merge runs again here, over the concatenated timeline. On regions already merged inside a
    chunk it is a no-op, which is why it is safe to apply twice.

    Chunks are sorted by their start rather than trusted in arrival order: under a Map the
    iterations complete in whatever order they finish, and a mis-ordered concatenation would
    interleave two chunks' regions and merge across a gap of minutes.
    """
    ordered = sorted(chunks, key=lambda item: item[0])
    absolute: list[Region] = []
    for offset, regions in ordered:
        for region in regions:
            absolute.append(
                Region(
                    round(region.start + offset, 6),
                    round(region.end + offset, 6),
                    region.kind,
                )
            )
    absolute.sort(key=lambda r: (r.start, r.end))

    merged: list[Region] = []
    for region in absolute:
        if merged and (region.start - merged[-1].end) <= cfg.speech_group_max_gap_sec:
            merged[-1] = Region(merged[-1].start, max(merged[-1].end, region.end), region.kind)
        else:
            merged.append(region)
    return merged


def counts_to_regions(
    counts: Sequence[int], cfg: SegmentConfig | None = None
) -> tuple[list[Region], list[Region]]:
    """Per-frame speaker counts into ``(speech_regions, overlap_regions)``.

    Speech is ``count >= 1``, overlap is ``count >= 2``. Both are shaped by the same
    ``vad_cfg`` durations, because a two-frame flicker of apparent overlap is no more
    real than a two-frame flicker of apparent speech, and excluding a spurious overlap
    from an embedding would cut a hole in audio that was never contaminated.

    Overlap regions are NOT subtracted from speech regions here. The embedding step
    wants both — it takes a sentence's speech and removes the overlapped parts
    (m2cv6's ``embedding.exclude_overlap: true``) — and doing the subtraction here
    would throw away the information needed to do it correctly per sentence.
    """
    cfg = cfg or SegmentConfig()
    if not counts:
        return [], []

    fd = cfg.frame_duration
    speech = [
        Region(round(a * fd, 6), round(b * fd, 6), "speech")
        for a, b in _shape_runs([c >= 1 for c in counts], cfg)
    ]
    overlap = [
        Region(round(a * fd, 6), round(b * fd, 6), "overlap")
        for a, b in _shape_runs([c >= 2 for c in counts], cfg)
    ]
    return speech, overlap


def runs_to_counts(runs: Sequence[Sequence[int]]) -> list[int]:
    """Expand the serving image's ``[[count, length], …]`` back to per-frame counts.

    The image run-length encodes because the raw array is ~21,330 values for a
    360-second chunk and a Step Functions payload is 256 KiB shared with the whole
    execution. Lossless, so this is an expansion rather than an approximation.

    Raises:
        ValueError: On a malformed pair or a non-positive length. A silently skipped run
            would shift every region after it, which is worse than failing.
    """
    counts: list[int] = []
    for index, run in enumerate(runs):
        if len(run) != 2:
            raise ValueError(f"runs[{index}] is not a [count, length] pair: {run!r}")
        value, length = int(run[0]), int(run[1])
        if length < 1:
            raise ValueError(f"runs[{index}] has non-positive length {length}")
        if value < 0:
            raise ValueError(f"runs[{index}] has negative count {value}")
        counts.extend([value] * length)
    return counts
