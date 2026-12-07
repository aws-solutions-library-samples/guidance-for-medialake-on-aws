"""One window's worth of transcription: budget checks, job polling, cue assembly.

Pure arithmetic and a caller-supplied poll callable. No boto3, no middleware — so the
awkward parts (the wall-clock budget, the terminal-status vocabulary, the concatenation
order) are testable without a deployment.

WHY THIS NODE EXISTS

A Media Lake async model job is exactly one model invocation, and the whisper model runs on
a Lambda pinned at the 900 s maximum. Measured on this deployment the ASR's real-time factor
is 1.121, so one invocation decodes roughly 800 s of speech and no more. Above that the job
does not degrade, it is killed: an asset of 13 minutes or more cannot be transcribed by one
job at all.

The fan-out therefore has to happen in the PIPELINE, which is also where Media2Cloud V6 puts
it. ``plan-time-windows`` splits the timeline, ``map-items`` fans out over the windows, and
this node is the per-window worker: it submits one job for its own window and waits for that
job, so N windows are N jobs running concurrently and the pipeline's wall time is the slowest
window rather than the sum.

WHY IT WAITS BY POLLING RATHER THAN ON A TASK TOKEN

The platform's sanctioned wait is ``wait-for-async-job``, a ``.waitForTaskToken`` node. It
cannot be used here, for two reasons that are both in the compiler rather than in this node:

* ``sfn_generator._build_map_items_states`` injects ``taskToken.$`` only when the processor
  ``_is_approval(...)`` — i.e. HUMAN_APPROVAL. A ``task_token`` processor is declared
  Map-eligible by ``_MAP_ELIGIBLE_PATTERNS`` but is compiled with the plain
  ``lambda:invoke`` shape and no token, so it raises on every iteration.
* The async-job router writes a completed job's ``output.json`` to the NODE's shared prefix.
  Under a Map every iteration shares that key, so N windows would overwrite one document and
  every window would read the last one's transcript.

Fixing both is the right end state and is recorded as such; it spans the pipelines compiler,
the node middleware and the async-job router, and would change the wait path every existing
async node depends on. Polling a job this node submitted itself needs none of that, and the
cost is bounded and small: the windows run concurrently, so the iteration idles for one
window's decode (~400 s at a 360 s budget) at 1024 MB — under a cent per window.

WHY THERE IS NO OFFSET ARITHMETIC HERE

The ASR is handed the FULL audio derivative plus ``regions``; it crops per region internally
and returns cues in ASSET time (see ``transcribe-speech``'s handler, which documents that
rebasing there would double-apply). A window is a subset of regions against that same
unchanged audio, so its cues come back already absolute and merging windows is a
concatenation. That is the property that makes this fan-out safe: there is no per-window
offset to get wrong, and therefore no way to silently relocate speech.

"""

from __future__ import annotations

from typing import Any, Final

from medialake_node_core.cues import range_bounds as _range_bounds
from polling import (
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    FAILED_STATUSES,
    SUCCEEDED_STATUSES,
    TRANSIENT_FAILURE_MARKERS,
    JobError,
    JobFailed,
    JobTimedOut,
    await_job,
    await_jobs,
    is_transient_failure,
    terminal_status,
)

__all__ = [
    "DEFAULT_MAX_CONTENT_SECONDS",
    "max_content_seconds",
    "DEFAULT_MAX_WAIT_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_REAL_TIME_FACTOR",
    "FAILED_STATUSES",
    "SUCCEEDED_STATUSES",
    "DecodeError",
    "JobFailed",
    "TRANSIENT_FAILURE_MARKERS",
    "is_transient_failure",
    "JobTimedOut",
    "await_job",
    "await_jobs",
    "concat_segments",
    "content_seconds",
    "terminal_status",
    "window_regions",
]

#: Measured real-time factor of this deployment's ONNX ASR at beam width 1: seconds of
#: wall per second of speech. 608 s of speech took ~684 s of a 900 s wall.
DEFAULT_REAL_TIME_FACTOR: Final = 1.121

#: The most speech one window may contain before this node REFUSES it, AT BEAM WIDTH 1.
#:
#: Derived from the model Lambda's own 900 s ceiling at the factor above, less a margin for
#: cold start and model load: 700 * 1.121 = 785 s, comfortably inside 900.
#:
#: A refusal rather than an attempt, and with the number in the message, because the
#: alternative is being killed at the timeout — which reports "the job failed" and tells the
#: operator nothing about why or by how much.
#:
#: **This is NOT the only ceiling, and it is often not the binding one.** There are two, and
#: they bound different things:
#:
#: * this one — WALL CLOCK. How much speech one model Lambda can decode inside 900 s.
#: * the models domain's ``AUDIO_MAX_INPUT_SECONDS`` — INPUT LENGTH. A per-model limit CDK
#:   sets from ``AudioModel.max_input_duration_seconds``: **300 s** for
#:   ``whisper-large-v3-turbo-onnx``, 1200 s for whisper-small.
#:
#: An earlier version of this comment said that second guard "is set by CDK and read nowhere,
#: so it does not actually fire". That was true when written and is now false — ``onnx-asr``
#: reads it in ``resolve_max_input_seconds`` and raises ``TranscriptionRequestError`` against
#: the summed span of the window. So for this deployment's ASR the binding ceiling is 300 s,
#: well below the 350 s this constant yields at beam 2, and content between the two passes
#: this node's refusal only to be refused image-side.
#:
#: That is survivable — the image's message is specific and names its own number — but it
#: means this node's message must not claim to describe the only wall. Set
#: ``modelMaxInputSeconds`` on the node to have the refusal happen here instead, with both
#: walls named; it is not defaulted because the value is per model and CDK owns it, and
#: hardcoding 300 here would silently drift from the model registry.
#:
#: Use :func:`max_content_seconds` rather than this constant directly: the budget SCALES WITH
#: BEAM WIDTH, and applying the beam-1 figure to a beam-2 request would let through a window
#: the model cannot finish.
DEFAULT_MAX_CONTENT_SECONDS: Final = 700.0


def max_content_seconds(beam_size: int | None) -> float:
    """The content ceiling for a given beam width.

    Linear in the beam, because beam search runs one decoder forward pass per beam per token
    and the decoder dominates a long decode. So beam 2 halves the window a single invocation
    can finish: 700 s of speech at width 2 is about 1569 s of work against a 900 s wall.

    Linear is also deliberately CONSERVATIVE — the encoder runs once regardless, so the true
    cost grows slightly slower than the beam. Erring this way costs an extra window; erring
    the other way costs a timeout, and a timeout is the failure this whole ceiling exists to
    convert into a message.

    A width of 0 or None means "the model's own default", which for this deployment's ONNX ASR
    is greedy — treated as 1 rather than as free.
    """
    beam = max(1, int(beam_size or 1))
    return DEFAULT_MAX_CONTENT_SECONDS / beam


#: The one error type this node's callers catch. It IS ``polling.JobError`` rather than a
#: subclass of it, so ``except DecodeError`` still catches a timed-out or unreadable job the
#: way it did before the polling moved into its own module — and so the shared module does
#: not carry a name that only makes sense in a decoder.
DecodeError = JobError


def window_regions(window: Any) -> list[dict[str, float]]:
    """The ``[{start, end}, …]`` a ``plan-time-windows`` item denotes, in seconds.

    Two shapes, because the planner has two modes and only one of them carries regions:

    * ``regions`` mode emits ``regions: [{start, end}, …]`` — whole units, used as-is.
    * ``fixed`` mode emits only the window's own ``start``/``end``, which IS the span to
      decode, so it becomes a single region.

    A window with an empty ``regions`` list is NOT silently promoted to its own span: in
    ``regions`` mode an empty list means the planner grouped nothing, and decoding the whole
    extent instead would transcribe silence the segmenter deliberately excluded. It is
    refused, because "transcribe more than you were asked to" reports success.
    """
    if not isinstance(window, dict):
        raise DecodeError(f"window must be an object, got {type(window).__name__}")

    if "regions" in window:
        raw = window.get("regions")
        if not isinstance(raw, list):
            raise DecodeError(f"window.regions must be a list, got {type(raw).__name__}")
        if not raw:
            raise DecodeError(
                "window carries an empty 'regions' list. In the planner's 'regions' mode "
                "that means nothing was grouped into this window; decoding its extent "
                "instead would transcribe audio the segmenter excluded, and report success."
            )
        regions: list[dict[str, float]] = []
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict) or "start" not in entry:
                raise DecodeError(f"window.regions[{index}] has no 'start': {entry!r}")
            regions.append({"start": float(entry["start"]), "end": float(entry["end"])})
        return regions

    if "start" in window and "end" in window:
        return [{"start": float(window["start"]), "end": float(window["end"])}]

    raise DecodeError(
        "window has neither 'regions' nor 'start'/'end'; it does not look like a "
        f"plan-time-windows item (keys: {sorted(window)})"
    )


def content_seconds(regions: list[dict[str, float]]) -> float:
    """Total speech inside a window — the number that predicts the decode's cost.

    Summed region duration, NOT the window's extent. The ASR crops per region and never
    decodes the gaps, so extent overstates the work; budgeting a decoder on extent is
    conservative but can split an asset with sparse speech far more than it needs.
    """
    return round(sum(max(0.0, r["end"] - r["start"]) for r in regions), 6)


def concat_segments(per_window: list[tuple[int, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    """Merge windows' cues into one series in asset time.

    Sorted by cue start, with the window index as the tie-break so the order is TOTAL and
    therefore deterministic — two windows can legitimately produce a cue at the same
    timestamp when their padded spans overlap (``plan_windows`` leaves overlaps in place on
    purpose), and an unstable sort there would reorder the transcript between identical
    runs.

    No de-duplication. An overlap decodes a little audio twice, and which of the two
    readings is better is a judgement this node cannot make; dropping one silently would
    also drop a genuine repetition. Downstream ``transcribe-speech`` already merges cues
    closer than a threshold, which is where that decision belongs.
    """
    flattened: list[tuple[float, int, dict[str, Any]]] = []
    for index, segments in per_window:
        for segment in segments:
            flattened.append((_segment_start(segment), index, segment))
    flattened.sort(key=lambda entry: (entry[0], entry[1]))
    return [segment for _, _, segment in flattened]


def _segment_start(segment: Any) -> float:
    """A cue's start in seconds, for ordering only.

    The ASR emits OTIO — ``timeRange.startTime`` is ``{value, rate}``, NOT a number — so this
    defers to the middleware's own ``range_bounds``, which is the function that already knows
    that shape and handles both the camelCase wire form and the snake_case segment-plane form.
    Re-deriving it here is how the two drift; an earlier version of this file called
    ``float()`` on the dict, silently scored every cue as 0.0, and left the ordering resting
    on sort stability by accident.

    Bare ``start`` is accepted as a fallback so a producer that has not adopted OTIO still
    orders correctly. An unreadable cue scores 0.0 rather than raising: one malformed cue must
    not lose the whole window's transcript, and the window index tie-break keeps the result
    deterministic either way.
    """
    if not isinstance(segment, dict):
        return 0.0

    span = segment.get("timeRange") or segment.get("time_range")
    if isinstance(span, dict):
        bounds = _range_bounds(span)
        if bounds is not None:
            return bounds[0]

    for key in ("start", "startTime", "startSeconds"):
        value = segment.get(key)
        if value is not None and not isinstance(value, dict):
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0
