"""pyannote segmentation's window and frame arithmetic.

Two separate griddings, and conflating them is the easy mistake:

**The model's own output grid.** ``segmentation-3.0`` maps ``num_samples`` of waveform
to ``num_frames`` of 7-class powerset logits. The mapping is a convolution stack, and
its two parameters are published in the model's pinned ``preprocessor_config.json``
as ``offset: 990`` and ``step: 270`` (samples). So frame *i* of a window beginning at
sample *s* covers ``[s + i*270, s + i*270 + 990]``, and there are
``(num_samples - 990) // 270 + 1`` of them.

That formula is not inferred from the config alone — it was measured against the
pinned graph at 1, 2, 5, 10, 20, 30, 60, 120 and 360 seconds and reproduces the output
length exactly at every one. :func:`frames_for_samples` is that formula, and
``FRAME_DURATION_SEC = 270 / 16000 = 0.016875`` is where the diarization node's frame
duration comes from — a number that should never be written as a literal again.

**The pipeline's sliding window.** Media2Cloud V6 ships pyannote's community-1
``pipeline_config.json``, which sets ``segmentation.duration: 10.0`` and
``segmentation.step: 1.0`` — a 10-second window advanced 1 second at a time. That is
not a performance setting. The model expresses at most
``max_speakers_per_chunk: 3`` speakers per window (7 powerset classes over 3 speakers,
at most ``max_speakers_per_frame: 2`` concurrent), so the window length bounds how
many distinct voices a single forward pass can represent. A six-person panel fed to
one pass loses three of them, and loses them silently — the output is a valid
three-speaker segmentation.

**Local speaker indices are per WINDOW, not per chunk.** The model has no notion of
identity, only of concurrency, so window 0's speaker 1 and window 1's speaker 1 are
unrelated. Nothing in this module tries to stitch them: that is what voiceprint
clustering is for, and a stitching heuristic here would silently decide identity in
the one place with the least evidence.

"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

#: From the pinned ``preprocessor_config.json`` of `pyannote/segmentation-3.0`
#: (``PyAnnoteFeatureExtractor``). Samples, not seconds.
CONV_OFFSET_SAMPLES: Final = 990
CONV_STEP_SAMPLES: Final = 270

#: The model's rate. A different rate is a different model: ``offset`` and ``step``
#: are expressed in samples, so re-rating the audio silently re-scales every frame.
SAMPLE_RATE: Final = 16000

#: ``270 / 16000``. The output frame period, exactly — and the only place this number
#: should be written down.
FRAME_DURATION_SEC: Final = CONV_STEP_SAMPLES / SAMPLE_RATE

#: From m2cv6's bundled ``pipeline_config.json``. Seconds.
WINDOW_DURATION_SEC: Final = 10.0
WINDOW_STEP_SEC: Final = 1.0

#: Also from that config: what one forward pass can express. Enforced nowhere in the
#: graph — it is the shape of ``logits[..., 7]`` — so it is recorded here because it
#: is the reason ``WINDOW_DURATION_SEC`` is 10 and not the whole chunk.
MAX_SPEAKERS_PER_WINDOW: Final = 3
MAX_SPEAKERS_PER_FRAME: Final = 2
NUM_POWERSET_CLASSES: Final = 7

#: Class index -> the set of locally-active speakers. Ordering confirmed against the
#: pinned model's own ``config.json`` ``id2label``: ``NO_SPEAKER``, ``SPEAKER_1..3``,
#: ``SPEAKERS_1_AND_2``, ``SPEAKERS_1_AND_3``, ``SPEAKERS_2_AND_3``. Which pair is which
#: matters — class 5 is A+C, not B+C.
POWERSET: Final[tuple[frozenset[int], ...]] = (
    frozenset(),  # 0  NO_SPEAKER
    frozenset({0}),  # 1  SPEAKER_1
    frozenset({1}),  # 2  SPEAKER_2
    frozenset({2}),  # 3  SPEAKER_3
    frozenset({0, 1}),  # 4  SPEAKERS_1_AND_2
    frozenset({0, 2}),  # 5  SPEAKERS_1_AND_3
    frozenset({1, 2}),  # 6  SPEAKERS_2_AND_3
)


class WindowError(ValueError):
    """The requested windowing cannot be satisfied by the input."""


def frames_for_samples(num_samples: int) -> int:
    """Output frames the graph produces for ``num_samples`` of input.

    Verified against the pinned graph at nine lengths from 1 s to 360 s. Returns 0
    for an input shorter than the convolution's receptive field, which is a real case
    — the tail window of a chunk can be a sliver — and not an error here.
    """
    if num_samples < CONV_OFFSET_SAMPLES:
        return 0
    return (num_samples - CONV_OFFSET_SAMPLES) // CONV_STEP_SAMPLES + 1


def frame_start_seconds(frame_index: int, *, window_start_sec: float = 0.0) -> float:
    """Start time of a frame, in the ORIGINAL audio's timebase.

    ``window_start_sec`` is what makes a per-window frame index addressable globally;
    omitting it is how every timestamp in a sliding-window pipeline ends up relative
    to its own window.
    """
    return window_start_sec + frame_index * FRAME_DURATION_SEC


@dataclass(frozen=True)
class Window:
    """One inference window, in both samples and seconds.

    Carries both because the caller needs samples to slice the array and seconds to
    place the result on the asset's timeline, and deriving one from the other at two
    call sites is how they drift.
    """

    index: int
    start_sample: int
    end_sample: int
    start_sec: float

    @property
    def num_samples(self) -> int:
        return self.end_sample - self.start_sample

    @property
    def num_frames(self) -> int:
        return frames_for_samples(self.num_samples)


def plan_windows(
    num_samples: int,
    *,
    duration_sec: float = WINDOW_DURATION_SEC,
    step_sec: float = WINDOW_STEP_SEC,
    sample_rate: int = SAMPLE_RATE,
) -> list[Window]:
    """Sliding windows covering ``num_samples``, m2cv6's geometry by default.

    The last window is ANCHORED TO THE END rather than truncated, when the step does
    not divide the remainder evenly. A truncated tail window is shorter than the
    model's training duration and its output is measurably worse, so the alternative
    would make the final seconds of every asset the least reliable — and those are
    disproportionately sign-off, outro and closing remarks. An anchored final window
    re-covers audio the previous window already saw, which costs one forward pass and
    is exactly the redundancy the 1-second step is already built on.

    Raises:
        WindowError: On a non-positive duration or step, or a step exceeding the
            duration — the latter would leave uncovered gaps, which is silent data
            loss rather than a slower run.
    """
    if duration_sec <= 0 or step_sec <= 0:
        raise WindowError(f"duration and step must be positive, got {duration_sec}/{step_sec}")
    if step_sec > duration_sec:
        raise WindowError(
            f"step {step_sec}s exceeds window {duration_sec}s, which would leave "
            "uncovered audio between windows"
        )
    if num_samples <= 0:
        return []

    win = int(round(duration_sec * sample_rate))
    hop = int(round(step_sec * sample_rate))

    # Shorter than one window: a single window over whatever there is. The graph
    # accepts it (its samples axis is dynamic) and refusing would drop short assets.
    if num_samples <= win:
        return [Window(0, 0, num_samples, 0.0)]

    windows: list[Window] = []
    start = 0
    index = 0
    while start + win <= num_samples:
        windows.append(Window(index, start, start + win, start / sample_rate))
        start += hop
        index += 1

    last_end = windows[-1].end_sample
    if last_end < num_samples:
        anchored = num_samples - win
        windows.append(Window(index, anchored, num_samples, anchored / sample_rate))
    return windows


def iter_batches(windows: list[Window], batch_size: int) -> Iterator[list[Window]]:
    """Group windows into batches.

    m2cv6's ``pipeline_config.json`` sets ``segmentation.batch_size: 32``. Batching
    matters more than it looks: at a 1-second step a 360-second chunk is 351 windows,
    and 351 single-window sessions spend most of their time in call overhead.
    """
    if batch_size < 1:
        raise WindowError(f"batch_size must be at least 1, got {batch_size}")
    for i in range(0, len(windows), batch_size):
        yield windows[i : i + batch_size]
