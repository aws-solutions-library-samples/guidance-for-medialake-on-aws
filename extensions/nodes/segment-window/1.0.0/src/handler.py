"""One fixed chunk's speaker segmentation: submit, poll, shape, and place on the timeline.

``plan-time-windows`` (fixed, 720) → ``map-items`` → this → ``diarize-segment``.

This is the worker of Media2Cloud V6's ``Map VAD processing``. m2cv6's
``StateFixedChunkingForVAD`` cuts the asset into ``fixed_chunk_size_secs`` (720) exact-boundary
chunks and one VAD invocation handles each, so no asset depends on a single segmentation call
finishing. ``diarize-segment`` then folds the per-chunk outputs.

WHY THIS NODE HAS TO EXIST AT ALL, RATHER THAN MAPPING THE EXISTING CHAIN

The VAD chain is ``diarize-segment-submit`` → ``wait-for-async-job`` → ``diarize-segment``:
three nodes across an async boundary. ``map-items``' ``processor`` is a single
``node_instance_id`` and it must be Lambda-backed, so that chain cannot be an ItemProcessor —
the crop, the per-iteration chunk resolution and the manifest fold were all built and tested
before anyone noticed there was nothing able to drive them. ``transcribe-window`` exists for
exactly the same reason on the transcribe side, and this follows it deliberately: one node
that submits its own job and polls for it. See ``polling.py`` for why the sanctioned
task-token wait is unavailable inside a Map.

WHY THE FLOORS ARE APPLIED HERE AND THE GROUPING IS NOT

m2cv6 applies ``min_speech_duration_sec`` and ``min_silence_duration_sec`` inside its VAD
Lambda, per chunk, and writes regions in absolute time — so that is what this does. What it
must NOT do is decide speech GROUPS: two regions 0.4 s apart are one group, and if a
720-second boundary lands in that gap a per-chunk answer invents a speaker turn the audio does
not contain. ``diarize-segment.merge_chunk_regions`` re-runs the group merge across the
concatenated timeline for that reason, so this node emits chunk-local regions and reports
where its frame 0 sits.

"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from polling import (  # noqa: E402
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    JobError,
    JobFailed,
    await_job,
    is_transient_failure,
)
from segmentation import (  # noqa: E402
    SegmentConfig,
    counts_to_regions,
    runs_to_counts,
)

__all__ = [
    "SEGMENT_MODE",
    "SEGMENT_MODEL_ID",
    "handler",
    "resolve_audio",
    "resolve_window",
    "segment_config_from",
]

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "VAD_CHUNK_SUBMITTED"
JOURNAL_COMPLETED = "VAD_CHUNK_COMPLETED"
JOURNAL_RETRIED = "VAD_CHUNK_RETRIED"

#: The invoke mode and model alias, both constants rather than config — this node exists to
#: segment, and a configurable mode would let it submit something whose result the shaping
#: below cannot read.
SEGMENT_MODE = "audio-segment"
SEGMENT_MODEL_ID = "pyannote-segmentation-3-0-onnx"

#: How many times a chunk whose job failed for an INFRASTRUCTURE reason is resubmitted.
#: One, for the same reason ``transcribe-window`` uses one: the signature skew this exists for
#: is per-container and transient, so a resubmission almost always lands on a healthy one.
DEFAULT_TRANSIENT_RETRIES = 1

#: The frame duration to fall back on when a job answers without one. Only a fallback: the
#: image reports its own, and shaping against the wrong grid places every region at the wrong
#: time without raising.
DEFAULT_FRAME_DURATION = 0.016875


def resolve_audio(config: dict[str, Any]) -> str:
    """The 16 kHz mono derivative to segment, from config only.

    Config only, deliberately, and for the reason ``transcribe-window.resolve_audio`` gives: a
    Map iteration's primary input is its CHUNK — a timeline — and carries no audio, so there is
    nothing to fall back to. Reading a stale key out of the chunk would segment the wrong asset
    and report success.
    """
    configured = str(config.get("audioUri") or config.get("audioS3Uri") or "").strip()
    if not configured:
        raise NodeContractError(
            "audioUri is required. A Map iteration's input is its chunk of the timeline and "
            "carries no audio, so point audioUri at audio-normalize's asr_derivative "
            "(e.g. {{nodes.audio_normalize.output.asr_derivative.uri}})."
        )
    if "{{" in configured:
        raise NodeContractError(
            f"unresolved variable in audioUri {configured!r} — the referenced upstream output "
            "was not present."
        )
    if not configured.startswith("s3://"):
        raise NodeContractError(f"audioUri must be an s3:// URI, got {configured!r}")
    return configured


def resolve_window(data: dict[str, Any]) -> dict[str, float]:
    """This iteration's ``{start, end}`` chunk, read from ``items``.

    ``items`` for the reason ``transcribe-window`` reads it: it is the one key that serves both
    wirings unchanged — ``plan-time-windows``' own output key, and the key inside a
    ``map-items`` chunk.

    Exactly ONE window per invocation is required, and more than one is REFUSED rather than
    looped over. A chunk carrying several would still segment correctly but this node reports a
    single ``chunk_start_sec``, so the fold would place every region in it by the first
    chunk's offset — silently stacking minutes of audio on top of each other. The Map must be
    configured with one item per iteration (``chunking`` absent, or size 1).
    """
    raw = data.get("items")
    if raw is None:
        raise NodeContractError(
            "no 'items' to segment. This node reads its chunk from plan-time-windows' "
            f"'items' output (keys present: {sorted(data)}). Wire it as the processor of a "
            "Map whose items_path is 'items'."
        )
    if not isinstance(raw, list) or not raw:
        raise NodeContractError(
            f"'items' is {raw!r}; expected a one-element list holding this iteration's chunk. "
            "An empty list would segment nothing and report success, which downstream is "
            "indistinguishable from an asset with no speech."
        )
    if len(raw) != 1:
        raise NodeContractError(
            f"'items' carries {len(raw)} chunks; this node segments exactly one per "
            "invocation. It reports a single chunk_start_sec, so a fold would rebase every "
            "region by the first chunk's offset and stack the rest on top of it. Configure "
            "the Map for one item per iteration."
        )
    window = raw[0]
    if not isinstance(window, dict):
        raise NodeContractError(f"items[0] is {type(window).__name__}, not a chunk object")
    try:
        start = float(window["start"])
        end = float(window["end"])
    except (KeyError, TypeError, ValueError) as exc:
        raise NodeContractError(
            f"items[0] has no usable start/end: {exc}. Without both bounds the crop would "
            "run to the end of the asset and overlap every later chunk."
        ) from exc
    if end <= start:
        raise NodeContractError(
            f"chunk {start:.3f}-{end:.3f} is empty or inverted; there is nothing to segment."
        )
    return {"index": int(window.get("index") or 0), "start": start, "end": end}


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"{key} must be a number: {exc}") from exc


def segment_config_from(config: dict[str, Any], frame_duration: float) -> SegmentConfig:
    """The vad_cfg durations, defaulting to m2cv6's.

    The same three keys ``diarize-segment`` reads, spelled the same way, so a pipeline
    configuring the chunked path and one configuring the whole-asset path use one vocabulary.
    """
    return SegmentConfig(
        frame_duration=frame_duration,
        min_speech_duration_sec=_float_config(
            config, "min_speech_duration_sec", SegmentConfig.min_speech_duration_sec
        ),
        min_silence_duration_sec=_float_config(
            config, "min_silence_duration_sec", SegmentConfig.min_silence_duration_sec
        ),
        speech_group_max_gap_sec=_float_config(
            config, "speech_group_max_gap_sec", SegmentConfig.speech_group_max_gap_sec
        ),
    )


def _submit(ctx: NodeContext, window: dict[str, float], *, audio_uri: str, log: Any) -> str:
    """Queue this chunk's segmentation job and return its id."""
    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )
    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": SEGMENT_MODEL_ID},
        {
            "audioUri": audio_uri,
            # The crop. Both bounds always, never one: the image clamps `endSec` to the audio
            # so the last chunk needs no special case here.
            "startSec": window["start"],
            "endSec": window["end"],
        },
        mode=SEGMENT_MODE,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            "chunkIndex": window["index"],
        },
    )
    job_id = response.get("jobId")
    if not job_id:
        raise NodeContractError(
            "the Models Service accepted the segmentation request without returning a jobId "
            f"(response keys: {sorted(response)}); there is nothing to wait for. An inline "
            "response here means `async_` did not reach the service."
        )
    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": str(job_id),
            "chunk_index": window["index"],
            "chunk_start": window["start"],
            "chunk_end": window["end"],
            "correlation_id": ctx.correlation_id,
        },
    )
    return str(job_id)


def _result_of(job: Any) -> dict[str, Any]:
    record = job if isinstance(job, dict) else {}
    result = record.get("result")
    return result if isinstance(result, dict) else {}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Segment one chunk and emit its regions in CHUNK-LOCAL time, with its own offset.

    Chunk-local plus ``chunk_start_sec``, not absolute, because the offset the fold must use is
    the one the image actually cropped at — it rounds to a sample boundary and can differ from
    the requested second. Rebasing here against the requested value would drift by up to a
    sample per chunk and there would be no way to notice.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    audio_uri = resolve_audio(config)
    window = resolve_window(data)

    attempts = int(_float_config(config, "transientRetries", DEFAULT_TRANSIENT_RETRIES)) + 1
    job_id = _submit(ctx, window, audio_uri=audio_uri, log=log)
    awaited: dict[str, Any] = {}
    for attempt in range(1, attempts + 1):
        try:
            awaited = await_job(
                job_id,
                ctx.models.get_job,
                sleep=time.sleep,
                now=time.monotonic,
                max_wait_seconds=_float_config(config, "maxWaitSeconds", DEFAULT_MAX_WAIT_SECONDS),
                poll_interval_seconds=_float_config(
                    config, "pollIntervalSeconds", DEFAULT_POLL_INTERVAL_SECONDS
                ),
            )
            break
        except JobFailed as exc:
            # Resubmitted inside THIS invocation, for the reason `transcribe-window` records:
            # the Models client keys idempotency on a per-invocation call index, so a second
            # invoke here gets a new key and a NEW job. A Step Functions retry would present
            # the same key and be handed the same failed job forever.
            if attempt >= attempts or not is_transient_failure(exc.detail):
                raise NodeContractError(str(exc)) from exc
            log.warning(
                JOURNAL_RETRIED,
                extra={
                    "journal_event": JOURNAL_RETRIED,
                    "job_id": exc.job_id,
                    "chunk_index": window["index"],
                    "attempt": attempt,
                    "of": attempts,
                    "detail": exc.detail,
                    "correlation_id": ctx.correlation_id,
                },
            )
            job_id = _submit(ctx, window, audio_uri=audio_uri, log=log)
        except JobError as exc:
            # An expired budget or an unreadable job document. Not retried: the budget is
            # already spent and re-waiting would only spend the next invocation's.
            raise NodeContractError(str(exc)) from exc

    result = _result_of(awaited.get("job"))
    runs = result.get("speakerCountRuns")
    if not isinstance(runs, list):
        raise NodeContractError(
            f"segmentation job {job_id} succeeded without speakerCountRuns "
            f"(result keys: {sorted(result)})"
        )

    frame_duration = result.get("frameDurationSec")
    if not isinstance(frame_duration, (int, float)) or frame_duration <= 0:
        raise NodeContractError(
            f"segmentation job {job_id} reported no usable frameDurationSec "
            f"({frame_duration!r}). Deriving it here would place every region at the wrong "
            "time without raising."
        )

    counts = runs_to_counts(runs)
    declared = result.get("numFrames")
    if isinstance(declared, int) and declared != len(counts):
        raise NodeContractError(
            f"segmentation job {job_id} declared {declared} frames but its runs expand to "
            f"{len(counts)}"
        )

    chunk_start = result.get("chunkStartSec")
    if not isinstance(chunk_start, (int, float)):
        raise NodeContractError(
            f"segmentation job {job_id} reported no chunkStartSec, so its regions cannot be "
            "placed on the asset's timeline. Falling back to the requested start would drift "
            "by up to a sample per chunk, and stacking every chunk at zero is what happens "
            "if the field is simply absent."
        )

    cfg = segment_config_from(config, float(frame_duration))
    speech, overlap = counts_to_regions(counts, cfg)

    log.info(
        JOURNAL_COMPLETED,
        extra={
            "journal_event": JOURNAL_COMPLETED,
            "job_id": job_id,
            "chunk_index": window["index"],
            "chunk_start_sec": float(chunk_start),
            "frames": len(counts),
            "speech_regions": len(speech),
            "overlap_regions": len(overlap),
            "waited_seconds": awaited.get("waited_seconds"),
            "polls": awaited.get("polls"),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # CHUNK-LOCAL, with the offset alongside. `diarize-segment.fold_chunk_manifest`
            # reads exactly these keys.
            "chunk_start_sec": float(chunk_start),
            "chunk_index": window["index"],
            "speech_regions": [
                {"start": r.start, "end": r.end, "duration": round(r.duration, 6)} for r in speech
            ],
            "overlap_regions": [
                {"start": r.start, "end": r.end, "duration": round(r.duration, 6)} for r in overlap
            ],
            "num_speech_regions": len(speech),
            "num_overlap_regions": len(overlap),
            "speech_seconds": round(sum(r.duration for r in speech), 3),
            "overlap_seconds": round(sum(r.duration for r in overlap), 3),
            # The WHOLE asset's duration, which the image reports even for a crop — the fold
            # publishes it and a per-chunk length would understate the asset.
            "audio_duration_sec": result.get("audioDurationSec"),
            "chunk_duration_sec": result.get("chunkDurationSec"),
            "frame_duration_sec": float(frame_duration),
            "num_frames": len(counts),
            "audio_uri": audio_uri,
            "job_id": job_id,
            "waited_seconds": awaited.get("waited_seconds"),
            "polls": awaited.get("polls"),
        }
    )
