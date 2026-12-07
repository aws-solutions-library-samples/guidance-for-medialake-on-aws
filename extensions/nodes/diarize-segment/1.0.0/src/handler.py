"""diarize-segment node handler (1.0.0) — the collect half.

Reads the finished `audio-segment` job and turns its run-length-encoded per-frame
speaker counts into two timelines: **speech** and **overlap**. It emits no speaker
identity, and that is the design rather than a shortfall — see :mod:`segmentation` for
why local speaker indices are per-window and must never be stitched.

Pairs with `diarize-segment-submit` across a `wait-for-async-job`. The submit node exists
because the mode is async-only; this node exists because the durations it applies are
m2cv6's `vad_cfg`, which is pipeline configuration rather than a property of the model,
so it belongs on this side of the boundary and not baked into the serving image.

WHY THE WIRE SHAPE IS COUNTS AND NOT LOGITS

The raw logits for a 360-second chunk are ~1.4 M floats. That fits no Step Functions
payload, and shipping it via S3 would need numpy — which a zip-packaged node does not
have. So the image folds the sliding windows into one concurrent-speaker count per frame,
which is the permutation-invariant quantity, and run-length encodes it: measured, 30
seconds of audio is 11 bytes of runs against 5,127 for the raw array.

"""

from __future__ import annotations

import logging
import os
import sys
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
from segmentation import (  # noqa: E402
    Region,
    SegmentConfig,
    counts_to_regions,
    merge_chunk_regions,
    runs_to_counts,
)

__all__ = [
    "fold_chunk_manifest",
    "handler",
    "resolve_job_id",
    "resolve_manifest_uri",
    "segment_config_from",
]

log = logging.getLogger(__name__)


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job id from a resumed ``wait-for-async-job`` payload.

    Accepts the handle nested under ``job_handle`` (what the wait node emits) or flat
    (what the submit node emits, for a pipeline wired without the wait step). Returns
    ``None`` when there is no job at all, which the caller distinguishes from a job it
    cannot find: the first is a skipped upstream and normal, the second is a wiring fault.
    """
    for source in (_record(data.get("job_handle")), data):
        job_id = source.get("job_id") or source.get("jobId")
        if isinstance(job_id, str) and job_id:
            return job_id
    return None


def segment_config_from(config: dict[str, Any], frame_duration: float) -> SegmentConfig:
    """Build the config, taking the frame duration from the MODEL's own report.

    The image returns ``frameDurationSec`` derived from the pinned
    ``preprocessor_config.json`` (``step: 270`` at 16 kHz). Using that rather than this
    node's default means a re-pin that changes the convolution stride cannot leave the
    node placing every region at the wrong time — which would not raise.
    """
    kwargs: dict[str, Any] = {"frame_duration": frame_duration}
    for name in (
        "min_speech_duration_sec",
        "min_silence_duration_sec",
        "speech_group_max_gap_sec",
    ):
        value = config.get(name)
        if value is not None:
            try:
                kwargs[name] = float(value)
            except (TypeError, ValueError) as exc:
                raise NodeContractError(f"{name} must be a number: {exc}") from exc
    try:
        return SegmentConfig(**kwargs)
    except ValueError as exc:
        raise NodeContractError(str(exc)) from exc


def resolve_manifest_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The map manifest to fold, or "" for the single-job path.

    Checked BEFORE the job id, because a chunked run has no job of its own and would
    otherwise be reported as a broken wire. The empty string rather than None so the caller
    reads it as "no manifest" without a second truthiness rule.
    """
    explicit = str(config.get("manifestUri") or "").strip()
    if explicit:
        return explicit
    for key in ("manifest_uri", "manifestUri"):
        candidate = data.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    manifest = data.get("manifest")
    if isinstance(manifest, dict):
        for key in ("uri", "manifest_uri"):
            candidate = manifest.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return ""


def fold_chunk_manifest(
    ctx: NodeContext, manifest_uri: str, cfg: SegmentConfig
) -> tuple[list[Region], list[Region], int, int, float | None]:
    """Combine a Map's per-chunk VAD outputs into one pair of region lists.

    Returns ``(speech, overlap, folded_chunks, failed_chunks, audio_duration_sec)``.

    This is m2cv6's ``Map VAD processing`` collected: each iteration segmented one
    ``fixed_chunk_size_secs`` chunk and shaped its own regions with the vad_cfg floors — the
    same place m2cv6 applies them, inside the VAD Lambda — and what remains is to rebase and
    group across the boundaries. :func:`merge_chunk_regions` does the grouping globally, and
    the reason it must is recorded there.

    ``map-items``' own ``concat`` reduce cannot be used: it reads ``results`` or ``items`` off
    the chunk-output ENVELOPE while the middleware writes ``{data, source_instance_id,
    source_handle, artifacts}``. Folding the manifest is the idiom that works, and the one
    ``transcribe-speech`` already uses.

    A FAILED chunk is counted and reported rather than silently omitted: under
    ``failure_policy.mode: tolerate`` its 720 seconds are a hole with no speech in them, and a
    hole is indistinguishable from silence to everything downstream.

    "Reported" means the ``chunks_failed`` field of this node's OUTPUT, alongside
    ``chunks_folded`` — see :func:`_output`. That is a correction: the count used to go only to
    ``log.info``, so the claim in this paragraph was true of the log and false of anything a
    consumer could read.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise NodeContractError(
            f"map manifest {manifest_uri} lists no chunks. The chunked VAD fan-out produced "
            "nothing, which is a broken wire rather than an asset with no speech."
        )

    speech_chunks: list[tuple[float, list[Region]]] = []
    overlap_chunks: list[tuple[float, list[Region]]] = []
    folded = 0
    failed = 0
    duration: float | None = None
    frame_duration: float | None = None

    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        index = int(chunk.get("index") or 0)
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise NodeContractError(
                f"map manifest {manifest_uri} chunk {index} names no output document; that "
                "chunk's speech would be silently dropped."
            )
        envelope = ctx.s3.get_json(output_uri)
        block = _record(envelope.get("data") if isinstance(envelope, dict) else None)
        if not block or block.get("failed"):
            failed += 1
            continue

        offset = block.get("chunk_start_sec")
        if not isinstance(offset, (int, float)):
            raise NodeContractError(
                f"chunk {index} reported no chunk_start_sec, so its regions cannot be placed "
                "on the asset's timeline. Assuming zero would stack every chunk at the top "
                "of the asset."
            )
        speech_chunks.append((float(offset), _regions_from(block.get("speech_regions"), "speech")))
        overlap_chunks.append(
            (float(offset), _regions_from(block.get("overlap_regions"), "overlap"))
        )
        if duration is None and isinstance(block.get("audio_duration_sec"), (int, float)):
            duration = float(block["audio_duration_sec"])
        # Every chunk carries the frame duration the MODEL reported, and the single-job path
        # refuses to run without it on the grounds that "deriving it here would place every
        # region at the wrong time without raising". This path used to ignore it and take a
        # literal fallback from config instead — the same defaulting the other path calls out
        # as unacceptable. Taking the first chunk's value holds both paths to one standard.
        if frame_duration is None and isinstance(block.get("frame_duration_sec"), (int, float)):
            reported = float(block["frame_duration_sec"])
            if reported > 0:
                frame_duration = reported
        folded += 1

    if folded == 0:
        raise NodeContractError(
            f"every one of the {len(chunks)} VAD chunks failed; there are no regions to "
            "merge. Reporting no speech here would read downstream as a silent asset."
        )

    return (
        merge_chunk_regions(speech_chunks, cfg),
        merge_chunk_regions(overlap_chunks, cfg),
        folded,
        failed,
        duration,
        frame_duration,
    )


def _regions_from(raw: Any, kind: str) -> list[Region]:
    """``[{start, end}, ...]`` into ``Region``s, refusing a row without usable bounds."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise NodeContractError(f"{kind}_regions is {type(raw).__name__}, not a list")
    out: list[Region] = []
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            raise NodeContractError(f"{kind}_regions[{index}] is not an object")
        try:
            out.append(Region(float(row["start"]), float(row["end"]), kind))
        except (KeyError, TypeError, ValueError) as exc:
            raise NodeContractError(
                f"{kind}_regions[{index}] has no usable start/end: {exc}"
            ) from exc
    return out


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    # THE CHUNKED PATH FIRST, because a run that has one must not fall through to the
    # single-job branch: that branch would find no job_id and refuse, reporting a broken
    # wire for a fan-out that worked.
    manifest_uri = resolve_manifest_uri(config, data)
    if manifest_uri:
        # The fold needs A frame duration to group with before it has read the chunks, and the
        # grouping only uses `speech_group_max_gap_sec`, so the config value is adequate HERE.
        # What is published must be the model's own, which the fold returns — see below.
        cfg = segment_config_from(config, float(config.get("frameDurationSec") or 0.016875))
        speech, overlap, folded, failed, duration, reported_frame = fold_chunk_manifest(
            ctx, manifest_uri, cfg
        )
        if reported_frame is None:
            raise NodeContractError(
                "no chunk reported a frame_duration_sec, so the published frame duration "
                "would be a local default rather than the model's own — the same defaulting "
                "the single-job path refuses, for the same reason."
            )
        return _output(
            ctx,
            speech,
            overlap,
            frame_duration=reported_frame,
            num_frames=None,
            audio_duration_sec=duration,
            audio_uri=data.get("audio_uri"),
            journal={"chunks_folded": folded, "chunks_failed": failed},
        )

    job_id = resolve_job_id(data)
    if job_id is None:
        raise NodeContractError(
            "no upstream segmentation job — this node collects the result of "
            "diarize-segment-submit across a wait-for-async-job step, and found neither "
            f"a job_handle nor a flat job_id in {sorted(data)}"
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        # The router only resumes on a terminal event, so a non-succeeded status here
        # means the job failed. Emitting empty regions instead would read downstream as
        # "this asset contains no speech", which is indistinguishable from a silent asset.
        raise NodeContractError(
            f"segmentation job {job_id} is {status!r}, not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _record(job.get("result"))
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
            f"({frame_duration!r}). Deriving it here would place every region at the "
            "wrong time without raising."
        )

    counts = runs_to_counts(runs)
    declared = result.get("numFrames")
    if isinstance(declared, int) and declared != len(counts):
        # The runs and the frame count disagreeing means the encoding is not what this
        # node thinks it is, and every region after the discrepancy would be misplaced.
        raise NodeContractError(
            f"segmentation job {job_id} declared {declared} frames but its runs expand "
            f"to {len(counts)}"
        )

    cfg = segment_config_from(config, float(frame_duration))
    speech, overlap = counts_to_regions(counts, cfg)

    return _output(
        ctx,
        speech,
        overlap,
        frame_duration=float(frame_duration),
        num_frames=len(counts),
        audio_duration_sec=result.get("audioDurationSec"),
        audio_uri=data.get("audio_uri")
        or _record(_record(data.get("job_handle")).get("metadata")).get("audio_uri"),
        journal={"job_id": job_id},
        # Where this invocation's frame 0 sits in the asset. 0.0 uncropped; under the
        # chunked fan-out it is what the collector rebases every region by, so it has to
        # come from the image rather than from the plan — see `_crop_for_chunk`.
        chunk_start_sec=float(result.get("chunkStartSec") or 0.0),
    )


def _output(
    ctx: NodeContext,
    speech: list[Region],
    overlap: list[Region],
    *,
    frame_duration: float,
    num_frames: int | None,
    audio_duration_sec: Any,
    audio_uri: Any,
    journal: dict[str, Any],
    chunk_start_sec: float = 0.0,
) -> NodeOutput:
    """The one output shape both paths return, so the two cannot drift apart."""
    speech_seconds = round(sum(r.duration for r in speech), 3)
    overlap_seconds = round(sum(r.duration for r in overlap), 3)

    log.info(
        "DIARIZATION_SEGMENTED",
        extra={
            "journal_event": "DIARIZATION_SEGMENTED",
            "frames": num_frames,
            "speech_regions": len(speech),
            "overlap_regions": len(overlap),
            "speech_seconds": speech_seconds,
            "correlation_id": ctx.correlation_id,
            **journal,
        },
    )

    return NodeOutput(
        data={
            # Both lists, not their difference: the embedding step takes a sentence's
            # speech and removes the overlapped parts (m2cv6's exclude_overlap), so it
            # needs both. Subtracting here would discard what it needs.
            "speech_regions": [
                {"start": r.start, "end": r.end, "duration": round(r.duration, 6)} for r in speech
            ],
            "overlap_regions": [
                {"start": r.start, "end": r.end, "duration": round(r.duration, 6)} for r in overlap
            ],
            "num_speech_regions": len(speech),
            "num_overlap_regions": len(overlap),
            "speech_seconds": speech_seconds,
            "overlap_seconds": overlap_seconds,
            "audio_duration_sec": audio_duration_sec,
            "frame_duration_sec": frame_duration,
            "num_frames": num_frames,
            "audio_uri": audio_uri,
            "chunk_start_sec": chunk_start_sec,
            # The fold's own bookkeeping, published rather than only logged.
            #
            # `fold_chunk_manifest` counts a chunk whose envelope carries no data block, or
            # carries `failed`, and continues. Its docstring said such a chunk is "counted and
            # REPORTED rather than silently omitted" — but the count went into `journal`, and
            # `journal` reached `log.info` only. A fold of 9 of 10 chunks therefore emitted a
            # region list missing up to 720 s of speech that was indistinguishable downstream
            # from an asset that is simply quiet there.
            #
            # `transcribe-speech` already publishes `failed_window_count` for exactly this
            # reason and says so; the asymmetry was the bug. Present even when zero and on both
            # paths, so a consumer reads them without probing for the key. `chunks_folded == 0`
            # identifies the single-job path, since the fold raises outright when every chunk
            # failed and so never returns zero folded.
            "chunks_folded": journal.get("chunks_folded", 0),
            "chunks_failed": journal.get("chunks_failed", 0),
        }
    )
