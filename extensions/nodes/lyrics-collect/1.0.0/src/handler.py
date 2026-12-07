"""Collect a finished lyrics transcription.

The second half of the lyrics chain: ``lyrics-transcribe-submit`` → ``wait-for-async-job``
→ this. Runs after the wait resumes the execution, reads the job's result, clamps the cues
and emits the ``transcribe-audio``-compatible surface.

**Output is byte-for-byte the same shape ``lyrics-transcribe`` emits** — the same sixteen
keys, the same ``transcript_summary``, the same clamp counters. That is the point: a
pipeline can swap the inline node for this pair without touching the metadata steps
downstream, and the transcript viewer does not learn a second format.

**All the arithmetic is here, none of it in submit.** Clamping needs the result and the
duration together, so splitting it would put the region bound in two nodes — and B4
established what that costs, because a double-applied offset is invisible in the output.
``duration_seconds`` is carried ACROSS the wait from submit rather than re-probed here, so
both halves agree on one number even if the asset record changes between them.

**PURE PRODUCER.** It writes no metadata. Wire ``output.segments`` into an
``update-asset-metadata`` step at ``grain=segments`` (``itemsSourcePath``) and
``output.transcript_summary`` into one at ``grain=asset`` (``sourcePath``), so every
metadata mutation is visible in the DAG.

"""

from __future__ import annotations

import logging
from typing import Any

from node_middleware import NodeContext, NodeInput, NodeOutput, cues, node_handler

logger = logging.getLogger(__name__)

JOURNAL_TRANSCRIBED = "LYRICS_TRANSCRIBED"
JOURNAL_EMPTY = "LYRICS_EMPTY"

__all__ = [
    "handler",
    "resolve_job_id",
]


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """Find the job id wherever the wait step left it.

    Three places, checked in order, because the shape depends on how the execution was
    resumed and a node should not care which: the submit node's own flat ``job_id``, a
    ``job_handle`` sub-object if some intermediate step nested it, and the completion
    payload the resume event carries. Mirrors ``structure-collect`` — a lyrics chain that
    read only one of the three would work in a manual re-run and fail on the event path,
    or the reverse.
    """
    handle = _as_record(data.get("job_handle"))
    for candidate in (
        data.get("job_id"),
        handle.get("job_id"),
        _as_record(data.get("completion_result")).get("job_id"),
    ):
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def _empty_output(
    *,
    asset_id: str,
    model_id: str,
    duration_seconds: float | None,
    reason: str,
    region_count: int,
) -> NodeOutput:
    """The no-lyrics answer, with every key the success path has."""
    return NodeOutput(
        data={
            "text": "",
            "language": None,
            "segments": [],
            "segment_count": 0,
            "character_count": 0,
            "asset_id": asset_id,
            "model_id": model_id,
            "duration_seconds": duration_seconds,
            "region_count": region_count,
            "clamped_count": 0,
            "dropped_count": 0,
            "quality": None,
            "skipped": True,
            "skipped_reason": reason,
            "status": "empty",
            "transcript_summary": cues.transcript_summary(
                status="empty",
                language=None,
                model_id=model_id,
                cue_count=0,
                character_count=0,
                duration_seconds=duration_seconds,
                clamped_count=0,
                dropped_count=0,
            ),
        },
        status="skipped",
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read the finished job and emit the lyrics."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = (config.get("assetId") or "").strip() or data.get("asset_id") or ""
    regions = data.get("regions") if isinstance(data.get("regions"), list) else []
    region_count = int(data.get("region_count") or len(regions))
    submitted_language = data.get("language")
    translate = bool(data.get("translate", False))
    model = str(data.get("model") or "lyrics-transcribe-default")
    fail_on_empty = bool(config.get("failOnEmpty", False))

    # How far into the ASSET the transcribed audio began. Non-zero when the upstream fed
    # a region-cropped stem, whose own timeline starts at zero. Read from config rather
    # than derived here: the node that cropped is the only one that knows, and two
    # components deriving "where the music is" from the same audio will eventually
    # disagree — with the disagreement showing up as cues on the wrong span.
    region_start_ms = 0.0
    configured_offset = config.get("regionStartMs")
    if configured_offset not in (None, ""):
        try:
            region_start_ms = max(0.0, float(configured_offset))
        except (TypeError, ValueError):
            # A malformed offset costs the REBASE, never the transcript — but it must be
            # visible, because silently transcribing at the wrong offset is the failure
            # this field exists to prevent.
            logger.warning(
                "LYRICS_OFFSET_UNREADABLE",
                extra={
                    "journal_event": "LYRICS_OFFSET_UNREADABLE",
                    "configured": repr(configured_offset),
                    "asset_id": asset_id,
                },
            )
            region_start_ms = 0.0
    offset_seconds = region_start_ms / 1000.0

    duration_seconds: float | None = None
    # Config FIRST, payload second. `wait-for-async-job` does not forward the submit
    # node's data — its output is only `job_handle`, `output_paths`, `terminal_status`
    # and friends — so a duration "carried across the wait" never arrives, and the clamp
    # silently ran unbounded on every asset. Reading it from a template ref is the same
    # correction `lyrics_meta` needed for `transcript_summary`: `sourcePath` reads the
    # INPUT payload, and the value being reached for is not in it.
    #
    # This is the ASSET's duration, which is the right bound because the cues are in
    # asset time once `regionStartMs` has been applied.
    for candidate in (config.get("durationSeconds"), data.get("duration_seconds")):
        if candidate in (None, ""):
            continue
        try:
            duration_seconds = float(candidate)
        except (TypeError, ValueError):
            continue
        else:
            break

    # The submit node self-skipped, so there is no job and nothing to collect. Not an
    # error: an instrumental asset legitimately reaches here with nothing behind it.
    if data.get("skipped") is True and not resolve_job_id(data):
        reason = str(data.get("skipped_reason") or "upstream_skipped")
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "detail": f"Upstream skipped ({reason}); there is no job to collect.",
                "correlation_id": ctx.correlation_id,
            },
        )
        return _empty_output(
            asset_id=asset_id,
            model_id=model,
            duration_seconds=duration_seconds,
            reason=reason,
            region_count=region_count,
        )

    job_id = resolve_job_id(data)
    if job_id is None:
        raise RuntimeError(
            "lyrics-collect: no job_id in the upstream output. Expected the submit node's "
            "flat `job_id`, a `job_handle.job_id`, or `completion_result.job_id` "
            f"(keys present: {sorted(data)}). Without one there is no result to collect."
        )

    if ctx.models is None:
        raise RuntimeError(
            "lyrics-collect: ctx.models is not configured; cannot reach the Models "
            "Service (MODELS_SERVICE_URL missing?)."
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        raise RuntimeError(
            f"lyrics-collect: job {job_id} is {status!r}, not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _as_record(job.get("result"))
    output = _as_record(result.get("output"))
    text = str(output.get("text") or "").strip()
    detected_language = output.get("language") or submitted_language
    raw_segments = output.get("segments")
    raw_segments = raw_segments if isinstance(raw_segments, list) else []
    quality = output.get("quality") if isinstance(output.get("quality"), dict) else None
    provider = _as_record(result.get("provider")) or _as_record(job.get("provider"))
    model_id = str(
        provider.get("providerModelId")
        or provider.get("modelId")
        or job.get("providerModelId")
        or model
    )

    items, clamped, dropped = cues.clamp_segments(
        raw_segments,
        duration_seconds,
        language=detected_language,
        translated=translate,
        offset_seconds=offset_seconds,
    )

    if not items:
        if fail_on_empty:
            raise RuntimeError(
                "lyrics-collect: the model returned no usable cues and failOnEmpty is set "
                f"(raw segments: {len(raw_segments)}, dropped: {dropped})."
            )
        log.warning(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "model_id": model_id,
                "job_id": job_id,
                "raw_segment_count": len(raw_segments),
                "dropped_count": dropped,
                "detail": (
                    "No usable lyric cues. Instrumental music is the ordinary reason, so "
                    "this is a skip rather than a failure — the downstream metadata "
                    "writers no-op instead of publishing an empty lane over a good one."
                ),
                "correlation_id": ctx.correlation_id,
            },
        )
        return _empty_output(
            asset_id=asset_id,
            model_id=model_id,
            duration_seconds=duration_seconds,
            reason="no_lyrics",
            region_count=region_count,
        )

    # With no probe, publish the last cue's end rather than 0 — see the module note in
    # cues.transcript_extent_seconds.
    reported_duration = duration_seconds
    duration_source = "submitted" if duration_seconds is not None else "transcript"
    if reported_duration is None:
        reported_duration = cues.transcript_extent_seconds(items)

    if quality and quality.get("probableLoop"):
        log.warning(
            "LYRICS_PROBABLE_LOOP",
            extra={
                "journal_event": "LYRICS_PROBABLE_LOOP",
                "asset_id": asset_id,
                "job_id": job_id,
                "compression_ratio": quality.get("compressionRatio"),
                "detail": (
                    "The transcript is repetitive enough to look like a decode loop, "
                    "which sung audio triggers far more than speech. REPORTED, not acted "
                    "on: repeated lyrics are also normal, so the judgement belongs to a "
                    "reviewer and to the WER baseline rather than to this node."
                ),
                "correlation_id": ctx.correlation_id,
            },
        )

    log.info(
        JOURNAL_TRANSCRIBED,
        extra={
            "journal_event": JOURNAL_TRANSCRIBED,
            "job_id": job_id,
            "model_id": model_id,
            "asset_id": asset_id,
            "cue_count": len(items),
            "character_count": len(text),
            "region_count": region_count,
            "language": detected_language,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "duration_source": duration_source,
            "quality_score": (quality or {}).get("score"),
            "tenant_id": ctx.tenant_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "text": text,
            "language": detected_language,
            "segments": items,
            "segment_count": len(items),
            "character_count": len(text),
            "asset_id": asset_id,
            "model_id": model_id,
            "duration_seconds": reported_duration,
            "region_count": region_count,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "quality": quality,
            "skipped": False,
            "skipped_reason": None,
            "status": "completed",
            "transcript_summary": cues.transcript_summary(
                status="completed",
                language=detected_language,
                model_id=model_id,
                cue_count=len(items),
                character_count=len(text),
                duration_seconds=reported_duration,
                clamped_count=clamped,
                dropped_count=dropped,
                quality=quality,
            ),
        }
    )
