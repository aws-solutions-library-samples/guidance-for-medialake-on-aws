"""Transcribe Audio node handler (1.4.1) — speech to timed transcript OUTPUTS.

Takes a fetchable audio URL, asks a speech-to-text model for a transcript through
the Models Service, and emits the result as node outputs: the full text, the
clamped OTIO-timed cues (ready for a segment-lane write), and an asset-whole
summary block.

This node is a PURE PRODUCER — it writes no metadata anywhere. Every metadata
mutation in a pipeline must be visible in the DAG as one of the two dedicated
metadata nodes, so the canonical transcription pipeline pairs this node
with two `update-asset-metadata` steps: one at `grain=segments` publishing
`output.segments` as a new version of a timeline namespace, and one at
`grain=asset` recording `output.transcript_summary` in the governed
`sch-system-asset-transcript` namespace.

Three boundaries are deliberate:

* **The provider is never touched here.** ``ctx.models.transcribe()`` calls the
  Models Service, which owns credential resolution, per-tenant policy, cost
  attribution and the provider-specific request shape. Swapping wizper for
  ElevenLabs is a config value, not a code change, and no API key is ever in
  reach of this node.
* **Normalization already happened.** The Models Service returns OpenTimelineIO
  time ranges (``start_time`` + ``duration`` — never an end), matching the Asset
  Service's ``TimeRange``. The timings pass through untouched — a node that
  recomputed timings would be a second place for the timebase to drift.
* **The output surface is TOTAL.** Every key this handler returns is present on
  every outcome, empty transcript included, and ``transcript_summary`` pre-shapes
  the asset-whole report in the governed namespace's own field names. Both
  properties exist for the same reason: a pipeline template that references a key
  which is absent gets the literal ``"{{nodes...}}"`` string substituted, and a
  governed namespace will either persist that verbatim into a string field or
  reject the whole write with a 422. A partial output surface is therefore a
  correctness problem downstream, not a convenience one.

The one piece of real arithmetic is the end clamp. Whisper-family models report
a final cue that ends slightly past the media (observed live: a 21.64s cue end on
21.6s of audio), and the segment plane validates a batch ALL-OR-NOTHING against
the asset's probed duration — so a single 40-millisecond overshoot would
otherwise discard an entire transcript at the downstream write. Cue ends are
clamped to the asset's own probed duration, which is the exact bound the write
path checks.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event names.
JOURNAL_TRANSCRIBED = "AUDIO_TRANSCRIBED"
JOURNAL_EMPTY = "TRANSCRIPT_EMPTY"

#: Default model when none is configured — fal's Whisper v3. Kept in step with
#: the manifest's ``default_value`` so a config that predates the field still
#: resolves to something with the ``transcribe`` capability.
DEFAULT_MODEL = "fal/fal-ai/wizper"


def _coerce_positive_float(value: Any) -> float | None:
    """Coerce a config value (int/float/blank string) to a float > 0, else None."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the subject asset id from config, then the upstream payload.

    Optional: this node writes nothing, but the id rides the outputs so the
    downstream metadata nodes can target the asset, and it lets the clamp read
    the asset's probed duration.
    """
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id:
        return asset_id
    detail = data.get("detail")
    if not isinstance(detail, dict):
        detail = {}
    candidate = (
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _resolve_audio_url(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the audio URL from config, then the upstream payload.

    ``inputs.data.url`` is what the ``presign-url`` node emits, which makes
    "presign then transcribe" work with no configuration at all.
    """
    url = str(config.get("audioUrl") or "").strip()
    if url:
        return url
    candidate = data.get("url") or data.get("audio_url") or data.get("audioUrl")
    return str(candidate).strip() if candidate else ""


def _resolve_audio_s3_uri(audio_url: str, data: dict[str, Any]) -> str | None:
    """The audio's ``s3://`` location, for transports that read the object themselves.

    ``presign-url`` emits both a presigned ``url`` and the ``s3://`` ``uri``. Only the URL
    reached the Models Service, so an internal model (for example
    ``internal/whisper-large-v3-turbo-ct2``) failed "the internal transcription transport
    needs `audioS3Uri`" on every presign-then-transcribe pipeline (found on a test deployment).
    """
    if audio_url.startswith("s3://"):
        return audio_url
    for key in ("uri", "s3_uri", "s3Uri", "audioS3Uri"):
        candidate = str(data.get(key) or "").strip()
        if candidate.startswith("s3://"):
            return candidate
    return None


def _resolve_model(config: dict[str, Any]) -> str:
    """Resolve the model reference — the override wins over the picker."""
    override = str(config.get("modelOverride") or "").strip()
    if override:
        return override
    return str(config.get("model") or "").strip() or DEFAULT_MODEL


def _provenance_model_id(provider: Any, configured: str) -> str:
    """Model id to report on the outputs, preferring what actually ran.

    The Models Service reports the concrete provider model it resolved to. That
    is what belongs on the provenance: a configured value may be an alias, and an
    alias can be re-pointed later, so recording it would leave the outputs
    claiming a model that no longer means what it did at transcription time.
    """
    if not isinstance(provider, dict):
        return configured
    provider_id = str(provider.get("id") or "").strip()
    provider_model_id = str(provider.get("modelId") or "").strip()
    if provider_id and provider_model_id:
        return f"{provider_id}/{provider_model_id}"
    return provider_model_id or provider_id or configured


def _transcript_summary(
    *,
    status: str,
    language: Any,
    model_id: str,
    cue_count: int,
    character_count: int,
    duration_seconds: float | None,
    clamped_count: int,
    dropped_count: int,
) -> dict[str, Any]:
    """The asset-whole summary block, in the field names of the governed
    ``sch-system-asset-transcript`` namespace.

    Emitted as ONE dict so the pipeline's ``update-asset-metadata`` step can
    reference it with a single ``sourcePath`` rather than eight
    ``{{nodes.transcribe.output.*}}`` placeholders. That is not a cosmetic
    preference: an unresolved placeholder is substituted as the LITERAL
    ``"{{nodes...}}"`` string, which a governed namespace either persists
    verbatim into a string field or rejects with a 422 that kills the step. One
    dict cannot be half-resolved.

    ``transcriptLayer`` is deliberately NOT here: this node does not write the
    lane and cannot know which namespace the pipeline's segment-writer step
    targets. The writer's step (or the template) supplies it — the canonical
    template merges a static ``{"transcriptLayer": "audio.transcript"}`` under
    this block.

    **Every key is always present and correctly typed**, on every return path
    of this handler. ``language`` degrades to ``"und"`` (ISO 639-2 for
    undetermined) rather than ``None``, because the field is filterable and a
    missing value would otherwise become an unfilterable hole; ``und`` is the
    standard way to say "the model did not tell us".
    """
    return {
        "transcriptStatus": status,
        "transcriptLanguage": str(language) if language else "und",
        "transcriptModel": model_id,
        "transcriptCueCount": cue_count,
        "transcriptCharacterCount": character_count,
        # 0 only when there is genuinely nothing to report — an empty transcript
        # of an unprobed source. The field is a number and null is not one, so
        # there is no way to say "unknown" in it; 0 next to
        # `transcriptStatus: completed` and a non-zero cue count read as a broken
        # run, which is why the caller derives a duration from the transcript
        # itself rather than passing None. See `_transcript_extent_seconds`.
        "transcriptDurationSeconds": float(duration_seconds) if duration_seconds else 0.0,
        "transcriptClampedCount": clamped_count,
        "transcriptDroppedCount": dropped_count,
    }


def _transcript_extent_seconds(items: list[dict[str, Any]]) -> float | None:
    """The end of the last cue, in seconds — a duration the transcript itself proves.

    Used only when the asset has no probed duration. Reporting 0 there was
    deliberate (the field is a number and null is not one) but it reads as a
    failed run: 0 seconds beside `transcriptStatus: completed` and a four-cue
    transcript describes something that did not happen. The last cue's end is a
    real, defensible number — speech was observed up to it — and it is always
    available on this path because a transcript with no readable cue does not
    reach here.

    It is a LOWER BOUND on the media, not the media's duration: trailing silence
    is invisible to a transcript. That is the honest thing to publish when the
    media was never probed, and it is strictly better than 0, which is not a
    lower bound on anything.

    Returns None when no cue has a readable range, so the caller keeps its own
    "nothing to report" answer rather than inheriting a fabricated 0.
    """
    ends = [
        bounds[1]
        for item in items
        if (bounds := _range_bounds(item.get("timeRange") or {})) is not None
    ]
    return max(ends) if ends else None


def _range_bounds(
    time_range: dict[str, Any],
) -> tuple[float, float, float, float] | None:
    """Return ``(start_s, end_s, start_rate, duration_rate)`` for an OTIO range.

    ``None`` when the range is not a readable OTIO ``{start_time, duration}``
    pair. The rates are carried back out so a clamp can be re-expressed in the
    provider's own timebase rather than silently normalising it to seconds.
    """
    if not isinstance(time_range, dict):
        return None
    # The one case boundary: the Models Service REST response is camelCase
    # (``startTime``); the segment plane's OTIO struct is snake
    # (``start_time``). Both are accepted here because this is exactly where
    # the wire is crossed — it is a case translation, not legacy tolerance.
    start = time_range.get("start_time") or time_range.get("startTime")
    duration = time_range.get("duration")
    if not isinstance(start, dict) or not isinstance(duration, dict):
        return None
    try:
        start_rate = float(start.get("rate") or 1) or 1.0
        duration_rate = float(duration.get("rate") or 1) or 1.0
        start_s = float(start.get("value", 0)) / start_rate
        duration_s = float(duration.get("value", 0)) / duration_rate
    except (TypeError, ValueError):
        return None
    return start_s, start_s + duration_s, start_rate, duration_rate


def _clamp_segments(
    segments: list[dict[str, Any]],
    duration_seconds: float | None,
    *,
    language: Any = None,
    translated: bool = False,
) -> tuple[list[dict[str, Any]], int, int]:
    """Convert wire segments to segment-plane items, clamping ends to the media.

    Returns ``(items, clamped_count, dropped_count)`` where each item is ready
    for a downstream ``update-asset-metadata`` step's ``itemsSourcePath``
    (grain=segments): ``{"timeRange": {...OTIO...}, "payload": {...}}``, the
    payload in the field names of the seeded ``sch-system-segment-transcript``
    schema — the cue text as ``label``, the provider's speaker tag verbatim as
    ``speaker`` (``speaker_0``; no cosmetic "Speaker X" prefix — display
    belongs to the UI), plus ``confidence``, ``language`` and ``translated``
    when known. Ids are NOT set: the server derives content-addressed
    deterministic ids.

    Why clamping rather than rejecting: a model's final cue routinely ends a few
    hundredths of a second past the media, and the segment plane validates a
    batch all-or-nothing, so the alternative to trimming that cue is throwing
    away the whole transcript at the write step. A cue that starts at or after
    the end of the media is dropped instead — there is no honest range to trim
    it to.
    """
    items: list[dict[str, Any]] = []
    clamped = 0
    dropped = 0

    for segment in segments:
        if not isinstance(segment, dict):
            dropped += 1
            continue
        # The Models Service speaks camelCase on the wire; the OTIO struct is snake.
        time_range = segment.get("timeRange") or segment.get("time_range") or {}
        text = str(segment.get("text") or "").strip()
        bounds = _range_bounds(time_range)
        if not text or bounds is None:
            dropped += 1
            continue

        start_s, end_s, start_rate, duration_rate = bounds
        if start_s < 0:
            dropped += 1
            continue

        if duration_seconds is not None:
            if start_s >= duration_seconds:
                # Entirely past the media — nothing truthful to trim it to.
                dropped += 1
                continue
            if end_s > duration_seconds:
                end_s = duration_seconds
                clamped += 1

        duration_s = end_s - start_s
        if duration_s <= 0:
            dropped += 1
            continue

        # The transcript text IS the segment label — that is the field the
        # asset UI's Segment Metadata tab renders and search indexes.
        payload: dict[str, Any] = {"label": text}
        speaker = segment.get("speaker")
        if speaker:
            payload["speaker"] = str(speaker)
        confidence = segment.get("confidence")
        if confidence is not None:
            try:
                payload["confidence"] = float(confidence)
            except (TypeError, ValueError):
                pass
        cue_language = segment.get("language") or language
        if cue_language:
            payload["language"] = str(cue_language)
        if translated:
            payload["translated"] = True

        items.append(
            {
                # Rebuilt in the provider's own timebase so a rate other than
                # seconds survives the clamp intact.
                "timeRange": {
                    "start_time": {"value": start_s * start_rate, "rate": start_rate},
                    "duration": {
                        "value": duration_s * duration_rate,
                        "rate": duration_rate,
                    },
                },
                "payload": payload,
            }
        )

    return items, clamped, dropped


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Transcribe audio and emit the transcript as node outputs.

    Flow:
        1. Resolve the model, the audio URL (config → ``inputs.data.url``) and
           the subject asset id (config → ``inputs.data.asset_id``).
        2. Call ``ctx.models.transcribe()``; the Models Service resolves the
           credential, invokes the provider and returns OTIO-timed segments.
        3. Clamp cue ends to the asset's probed duration (see
           :func:`_clamp_segments`).
        4. Emit everything as outputs. WRITES ARE NOT THIS NODE'S JOB: wire
           ``output.segments`` into an ``update-asset-metadata`` step at
           ``grain=segments`` (via ``itemsSourcePath``) and
           ``output.transcript_summary`` into one at ``grain=asset`` (via
           ``sourcePath``), so every metadata mutation is visible in the DAG.

    Args:
        ctx: Node execution context (``ctx.models``, ``ctx.assets``).
        inputs: Upstream payload — supplies the audio URL and asset id by default.

    Returns:
        A :class:`NodeOutput` whose ``data`` carries ``text``, ``language``,
        ``segments`` (the clamped ``{timeRange, payload}`` items),
        ``segment_count``, ``character_count``, ``asset_id``, ``model_id``,
        ``duration_seconds``, ``clamped_count``, ``dropped_count``, ``skipped``,
        ``status`` and ``transcript_summary``. An empty transcript returns
        ``status="skipped"`` unless ``failOnEmpty`` is on.

    Raises:
        ValueError: No audio URL, or an empty transcript with ``failOnEmpty`` on.
        RuntimeError: ``ctx.models`` not wired by the middleware.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    model = _resolve_model(config)
    audio_url = _resolve_audio_url(config, data)
    asset_id = _resolve_asset_id(config, data)
    fail_on_empty = bool(config.get("failOnEmpty", False))
    language = str(config.get("language") or "").strip()
    translate = bool(config.get("translate", False))
    # Speaker diarization. Requestable, not guaranteed:
    # support is per-endpoint, so the result reports whether it actually happened and
    # this node passes that through rather than letting a caller infer it from a
    # transcript full of null speakers.
    diarize = bool(config.get("diarize", False))
    raw_max_speakers = config.get("maxSpeakers")
    max_speakers: int | None = None
    if diarize and raw_max_speakers not in (None, ""):
        try:
            candidate = int(raw_max_speakers)
        except (TypeError, ValueError):
            candidate = 0
        # Silently ignored rather than fatal when nonsensical: it is a HINT, and
        # failing a whole transcription over a bad hint trades a good transcript for
        # nothing. The service bounds it to 1-32 anyway.
        if 1 <= candidate <= 32:
            max_speakers = candidate

    if not audio_url:
        raise ValueError(
            "transcribe-audio: no audio URL available — set 'audioUrl', or connect "
            "an upstream node that emits a fetchable 'url' (e.g. presign-url)."
        )
    if "{{" in audio_url:
        # An unresolved template would be sent to the provider as a literal URL
        # and come back as an opaque fetch failure.
        raise ValueError(
            f"transcribe-audio: unresolved variable in audioUrl {audio_url!r} — the "
            "referenced upstream output was not present."
        )
    if ctx.models is None:
        raise RuntimeError(
            "transcribe-audio: ctx.models is not configured; cannot reach the "
            "Models Service (MODELS_SERVICE_URL missing?)."
        )

    log.info(
        "transcribe-audio: requesting transcription",
        extra={
            "model": model,
            "asset_id": asset_id,
            "language": language or "auto",
            "translate": translate,
            "diarize": diarize,
            "max_speakers": max_speakers,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    result = ctx.models.transcribe(
        model,
        audio_url,
        # An s3:// location is not a fetchable URL, and an INTERNAL transport
        # refuses to presign one: those endpoints run in this account under their
        # own execution role and read the object themselves. The middleware takes
        # both and lets the resolved transport pick, precisely because the caller
        # cannot know which one an alias resolves to — but this node never passed
        # the S3 form, so every internal transcription model failed with "the
        # internal transcription transport needs `audioS3Uri`" no matter how it
        # was configured. Passed ALONGSIDE audio_url, never instead of it, so an
        # external provider still gets the URL it needs.
        audio_s3_uri=_resolve_audio_s3_uri(audio_url, data),
        language=language or None,
        translate=translate,
        diarize=diarize,
        max_speakers=max_speakers,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    output = result.get("output") or {}
    text = str(output.get("text") or "").strip()
    detected_language = output.get("language")
    raw_segments = output.get("segments")
    raw_segments = raw_segments if isinstance(raw_segments, list) else []
    model_id = _provenance_model_id(result.get("provider"), model)

    log.info(
        JOURNAL_TRANSCRIBED,
        extra={
            "journal_event": JOURNAL_TRANSCRIBED,
            "model_id": model_id,
            "asset_id": asset_id,
            "character_count": len(text),
            "cue_count": len(raw_segments),
            "language": detected_language,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # --- No speech ---------------------------------------------------------
    if not text and not raw_segments:
        reason = "the model found no speech in the audio"
        if fail_on_empty:
            raise ValueError(f"transcribe-audio: {reason}.")
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "model_id": model_id,
                "tenant_id": ctx.tenant_id,
            },
        )
        # The empty path carries the SAME keys as the success path. A downstream
        # step that reads `duration_seconds` must not have to know which branch
        # produced its input — a template reference to a missing key resolves to
        # the literal placeholder text.
        return NodeOutput(
            data={
                "text": "",
                "language": detected_language,
                "segments": [],
                "segment_count": 0,
                "character_count": 0,
                "asset_id": asset_id,
                "model_id": model_id,
                "duration_seconds": None,
                "clamped_count": 0,
                "dropped_count": 0,
                "skipped": True,
                "skipped_reason": reason,
                "status": "empty",
                # Present on EVERY outcome — the output surface is total, and a
                # downstream branch reading `diarized` must not get a missing key on
                # the empty path.
                "diarization_requested": diarize,
                "diarized": False,
                "transcript_summary": _transcript_summary(
                    status="empty",
                    language=detected_language,
                    model_id=model_id,
                    cue_count=0,
                    character_count=0,
                    duration_seconds=None,
                    clamped_count=0,
                    dropped_count=0,
                ),
            },
            status="skipped",
        )

    # --- Clamp to the media -------------------------------------------------
    # Only read the asset when a bound is actually needed: an explicit override
    # short-circuits it.
    duration_seconds = _coerce_positive_float(config.get("durationSeconds"))
    duration_source = "config" if duration_seconds is not None else "none"
    if duration_seconds is None and asset_id and ctx.assets is not None:
        duration_seconds = ctx.assets.get_duration_seconds(asset_id)
        duration_source = "asset" if duration_seconds is not None else "unprobed"

    items, clamped, dropped = _clamp_segments(
        raw_segments,
        duration_seconds,
        language=detected_language,
        translated=translate,
    )

    # What the SUMMARY reports, which is not always the clamp bound. With no probe
    # there is no bound — nothing was clamped — but the transcript still proves
    # speech up to its last cue, so that is what gets published instead of 0.
    reported_duration = duration_seconds
    if reported_duration is None:
        reported_duration = _transcript_extent_seconds(items)
        if reported_duration is not None:
            duration_source = "transcript"

    if duration_seconds is None:
        # UNCONDITIONAL. This used to live inside `if clamped or dropped:`, so an
        # unprobed asset produced no signal at all: no clamp (there was no bound
        # to clamp against), no warning, and a 0 in the summary. The absence of a
        # bound is the thing worth knowing — a cue that overshoots the media is
        # written as-is on this path.
        log.warning(
            "transcribe-audio: no media duration available, cues are unbounded",
            extra={
                "asset_id": asset_id,
                "duration_source": duration_source,
                "reported_duration_seconds": reported_duration,
                "cue_count": len(items),
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
            },
        )

    if clamped or dropped:
        log.info(
            "transcribe-audio: adjusted cues to the media bound",
            extra={
                "asset_id": asset_id,
                "duration_seconds": duration_seconds,
                "duration_source": duration_source,
                "clamped": clamped,
                "dropped": dropped,
                "tenant_id": ctx.tenant_id,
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
            "duration_seconds": duration_seconds,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "skipped": False,
            # ``NodeOutput.status`` lands in metadata.json, which templates cannot
            # reach — so the outcome is restated here, in data, where a downstream
            # node can actually read it.
            "status": "completed",
            # `diarization_requested` AND `diarized` both, because the pair is the
            # diagnosis: requested-but-not-diarized means the endpoint cannot label
            # speakers, which reads identically to "nobody spoke" from the segments
            # alone. A voice pipeline branches on this.
            "diarization_requested": diarize,
            "diarized": bool(output.get("diarized"))
            or any(item.get("payload", {}).get("speaker") for item in items),
            "transcript_summary": _transcript_summary(
                status="completed",
                language=detected_language,
                model_id=model_id,
                cue_count=len(items),
                character_count=len(text),
                duration_seconds=reported_duration,
                clamped_count=clamped,
                dropped_count=dropped,
            ),
        }
    )
