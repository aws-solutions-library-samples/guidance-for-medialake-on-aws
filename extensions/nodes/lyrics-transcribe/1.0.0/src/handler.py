"""Transcribe sung lyrics from an asset's music regions.

The lyrics twin of ``transcribe-audio``: same output surface, same clamp discipline, same
pure-producer rule. What differs is the three things that make it a LYRICS node rather
than a speech one.

**1. It reads the 16 kHz mono ASR derivative, not the analysis master.** ``audio-normalize``
emits both — a 44.1 kHz stereo master for the timing-sensitive analysers and an
``asr_derivative`` at exactly the rate Whisper wants, transcoded from the local master so
the source decodes once for the whole pipeline. Handing the master to an ASR model means
somebody resamples 44100→16000, a non-integer ratio that aliases badly enough to cost word
error rate, and does it per region rather than once per asset. So this node insists on the
derivative and says so when it is missing, rather than passing the master and letting the
quality quietly drop.

**2. It passes an ``s3://`` URI, not just a presigned URL.** The internal transport runs in
this account under its own role and reads the object itself. Presigning for it would mint a
credential nobody needs and put an expiry on a job that may queue. Both are sent, because
this node does not know which transport its alias resolves to — the service picks.

**3. It passes REGIONS and does not crop.** The runner holds the decoded samples, so a
region is a slice there; cropping here would mean ffmpeg in this node, a temporary object
per region, and the region arithmetic in two places. Whoever crops must rebase, and a
double-applied offset is invisible in the output — B4 settled this, expensively.

**PURE PRODUCER.** It writes no metadata. Wire ``output.segments`` into an
``update-asset-metadata`` step at ``grain=segments`` (``itemsSourcePath``) and
``output.transcript_summary`` into one at ``grain=asset`` (``sourcePath``), so every
metadata mutation is visible in the DAG.

**Output is total.** Every key is present on every return path, because a pipeline
template referencing an absent key gets the literal ``"{{nodes...}}"`` string substituted,
which a governed namespace either persists verbatim or rejects with a 422 that kills the
step.

**INLINE ONLY, AND THAT IS A REAL LIMIT.** This node calls the Models Service
synchronously, so it is bounded by API Gateway's hard 29-second connection timeout (and
``models-api``'s own 35 s). Measured: ``whisper-small-onnx`` decodes at RTF ~0.25 on its
arm64 Lambda, so **any audio over roughly 100 seconds cannot be transcribed through this
node** — the call dies with ``Sandbox.Timedout``, an error naming nothing about the cause.

For a local model, or for long audio, use ``lyrics-transcribe-submit`` →
``wait-for-async-job`` → ``lyrics-collect``, which emit this node's exact output surface.
This node is kept because an external provider answering in a second or two is legitimately
better served inline, with no queue, no wait state and no second Lambda. Which one fits is
a property of the alias, and the pipeline author knows it where neither node can infer it.

"""

from __future__ import annotations

import logging
from typing import Any

from node_middleware import NodeContext, NodeInput, NodeOutput, cues, node_handler

logger = logging.getLogger(__name__)

JOURNAL_TRANSCRIBED = "LYRICS_TRANSCRIBED"
JOURNAL_EMPTY = "LYRICS_EMPTY"

#: Default alias. An alias, not a provider model id, so re-pinning the model is a catalog
#: change rather than an edit to every pipeline that transcribes lyrics.
DEFAULT_MODEL = "lyrics-transcribe-default"

__all__ = [
    "handler",
    "resolve_asr_audio",
    "resolve_regions",
]


def resolve_asr_audio(config: dict[str, Any], data: dict[str, Any]) -> tuple[str, str | None]:
    """The ASR audio's ``s3://`` URI and its presigned URL, if there is one.

    Priority: explicit config → ``audio-normalize``'s ``asr_derivative`` → the plain
    ``asr_derivative_uri`` some upstreams echo.

    THE ANALYSIS MASTER IS NOT AN ACCEPTABLE FALLBACK, and refusing it is the point. It is
    44.1 kHz stereo; an ASR model wants 16 kHz mono. Accepting it would mean a resample
    somewhere downstream at a non-integer ratio, per region, costing word error rate with
    nothing in the output saying why. ``audio-normalize`` already emits the right thing —
    it just has to be asked (``emit_asr_derivative: true``), and that is a pipeline
    configuration error worth naming rather than papering over.
    """
    configured = (config.get("audioS3Uri") or "").strip()
    if configured:
        if "{{" in configured:
            raise ValueError(
                f"lyrics-transcribe: unresolved variable in audioS3Uri {configured!r} — the "
                "referenced upstream output was not present."
            )
        if not configured.startswith("s3://"):
            raise ValueError(
                f"lyrics-transcribe: audioS3Uri must be an s3:// URI, got {configured!r}"
            )
        return configured, (config.get("audioUrl") or "").strip() or None

    derivative = data.get("asr_derivative")
    if isinstance(derivative, dict):
        uri = derivative.get("uri") or derivative.get("s3Uri")
        if isinstance(uri, str) and uri.startswith("s3://"):
            return uri, derivative.get("url") or derivative.get("presignedUrl")

    echoed = data.get("asr_derivative_uri")
    if isinstance(echoed, str) and echoed.startswith("s3://"):
        return echoed, None

    raise ValueError(
        "lyrics-transcribe: no ASR audio found. This node needs Audio Normalize's 16 kHz "
        "mono asr_derivative — set `emit_asr_derivative: true` on that node, or pass "
        "config.audioS3Uri explicitly. It deliberately will NOT fall back to the 44.1 kHz "
        "analysis master: resampling that to 16 kHz is a non-integer ratio whose aliasing "
        "costs transcription quality silently."
    )


def resolve_regions(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, int]]:
    """The music spans to transcribe, in asset-relative milliseconds.

    Read from the upstream detector's ``regions`` or ``music_segments``, or from the
    structure chain's regions. An EMPTY list means the whole file, which is every asset in
    the pipeline today because there is no music detector yet — so that has to be the
    ordinary path rather than a special case.

    Regions are carried through rather than re-derived, for the same reason the structure
    node carries them: two components deriving "where the music is" from the same audio
    will eventually disagree, and the disagreement shows up as cues attributed to the
    wrong span.
    """
    configured = config.get("regions")
    if isinstance(configured, list) and configured:
        return _coerce_regions(configured)
    for key in ("regions", "music_segments"):
        candidate = data.get(key)
        if isinstance(candidate, list) and candidate:
            coerced = _coerce_regions(candidate)
            if coerced:
                return coerced
    return []


def _coerce_regions(raw: list[Any]) -> list[dict[str, int]]:
    """Normalise region dicts to ``{startMs, endMs}``, dropping unreadable ones.

    ``endMs`` absent or 0 is preserved as 0 rather than being resolved here: 0 means "to
    the end of the file" and only the runner knows the file's length. Resolving it with a
    duration this node happens to have would put the same bound in two places, which is
    the shape of the B4 bug.
    """
    regions: list[dict[str, int]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        start = entry.get("startMs", entry.get("start_ms"))
        end = entry.get("endMs", entry.get("end_ms", 0))
        try:
            start_ms = int(start or 0)
            end_ms = int(end or 0)
        except (TypeError, ValueError):
            continue
        if start_ms < 0:
            continue
        regions.append({"startMs": start_ms, "endMs": end_ms})
    return regions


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
    """Transcribe the asset's music regions and emit the lyrics as node outputs."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    model = (config.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    asset_id = (config.get("assetId") or "").strip() or data.get("asset_id") or ""
    if isinstance(asset_id, str) and "{{" in asset_id:
        raise ValueError(
            f"lyrics-transcribe: unresolved variable in assetId {asset_id!r} — the "
            "referenced upstream output was not present."
        )

    audio_s3_uri, audio_url = resolve_asr_audio(config, data)
    regions = resolve_regions(config, data)
    language = (config.get("language") or "").strip() or None
    translate = bool(config.get("translate", False))
    fail_on_empty = bool(config.get("failOnEmpty", False))

    if ctx.models is None:
        raise RuntimeError(
            "lyrics-transcribe: ctx.models is not configured; cannot reach the Models "
            "Service (MODELS_SERVICE_URL missing?)."
        )

    # Duration resolution order, and the ORDER is the point: an explicit config value
    # beats a probe, a probe beats nothing, and "nothing" is tracked as its own state
    # rather than folded into 0 — a clamp against 0 would drop every cue.
    duration_seconds: float | None = None
    duration_source = "unprobed"
    configured_duration = config.get("durationSeconds")
    if configured_duration not in (None, ""):
        try:
            duration_seconds = float(configured_duration)
            duration_source = "config"
        except (TypeError, ValueError):
            duration_seconds = None
    if duration_seconds is None and asset_id and ctx.assets is not None:
        probed = ctx.assets.get_duration_seconds(asset_id)
        if probed:
            duration_seconds = float(probed)
            duration_source = "asset"

    log.info(
        "lyrics-transcribe: requesting transcription",
        extra={
            "model": model,
            "asset_id": asset_id,
            "audio_s3_uri": audio_s3_uri,
            "region_count": len(regions),
            "language": language or "auto",
            "translate": translate,
            "duration_source": duration_source,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    result = ctx.models.transcribe(
        model,
        # Sent alongside the s3 URI. An internal transport uses the latter; an external
        # provider needs the former, and this node does not decide which it got.
        audio_url or audio_s3_uri,
        audio_s3_uri=audio_s3_uri,
        language=language,
        translate=translate,
        regions=regions or None,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    output = result.get("output") or {}
    text = str(output.get("text") or "").strip()
    detected_language = output.get("language") or language
    raw_segments = output.get("segments")
    raw_segments = raw_segments if isinstance(raw_segments, list) else []
    quality = output.get("quality") if isinstance(output.get("quality"), dict) else None
    provider = result.get("provider") or {}
    model_id = str(provider.get("providerModelId") or provider.get("modelId") or model)

    items, clamped, dropped = cues.clamp_segments(
        raw_segments,
        duration_seconds,
        language=detected_language,
        translated=translate,
    )

    if not items:
        if fail_on_empty:
            raise RuntimeError(
                "lyrics-transcribe: the model returned no usable cues and failOnEmpty is "
                f"set (raw segments: {len(raw_segments)}, dropped: {dropped})."
            )
        log.warning(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "model_id": model_id,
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
            region_count=len(regions),
        )

    # With no probe, publish the last cue's end rather than 0 — see the module note in
    # cues.transcript_extent_seconds.
    reported_duration = duration_seconds
    if reported_duration is None:
        reported_duration = cues.transcript_extent_seconds(items)
        duration_source = "transcript"

    if quality and quality.get("probableLoop"):
        log.warning(
            "LYRICS_PROBABLE_LOOP",
            extra={
                "journal_event": "LYRICS_PROBABLE_LOOP",
                "asset_id": asset_id,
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
            "model_id": model_id,
            "asset_id": asset_id,
            "cue_count": len(items),
            "character_count": len(text),
            "region_count": len(regions),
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
            "region_count": len(regions),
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
