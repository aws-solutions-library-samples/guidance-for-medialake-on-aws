"""Submit an async lyrics transcription and return a job handle.

The first half of the lyrics chain: ``lyrics-transcribe-submit`` → ``wait-for-async-job``
→ ``lyrics-collect``. It resolves the audio and the music regions, queues the
transcription, and returns a ``job_id`` for something else to wait on.

**WHY THIS EXISTS AT ALL, given that ``lyrics-transcribe`` already transcribes.** Because
the inline route cannot reach a local ASR model, and that is a service limit rather than a
tuning problem. API Gateway terminates a connection at 29 seconds; ``models-api`` has a
35 second timeout. ``whisper-small-onnx`` decodes at RTF ~0.25 on its arm64 Lambda, so two
minutes of audio takes ~30 seconds and the inline call dies with ``Sandbox.Timedout`` — an
error naming nothing about the cause. Measured, not predicted. At that RTF **any audio over
roughly 100 seconds excludes the inline path**, which is most music.

``lyrics-transcribe`` is kept rather than replaced: an external provider that answers in a
second or two is legitimately better served inline, with no queue, no wait state and no
second Lambda. This node is for the local model and for long audio. The one that fits is a
property of the alias, which the pipeline author knows and neither node can infer.

**Mirrors ``structure-analyze-submit`` deliberately**, down to the flat ``job_id``, because
the audio pipeline already has this shape for separation and structure and a third variant
would be a third thing to learn.

**It does not clamp, rebase or summarise.** All of that needs the RESULT, so it belongs to
``lyrics-collect``. Splitting it any other way would mean the region arithmetic lived in
two nodes, and B4 established what that costs: a double-applied offset is invisible in the
output.

"""

from __future__ import annotations

import logging
from typing import Any

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "LYRICS_SUBMITTED"
JOURNAL_SKIPPED = "LYRICS_SUBMIT_SKIPPED"

#: Default alias. An alias, not a provider model id, so re-pinning the model is a catalog
#: change rather than an edit to every pipeline that transcribes lyrics.
DEFAULT_MODEL = "lyrics-transcribe-default"

#: The EventBridge source ``wait-for-async-job`` matches on to resume the execution.
MODELS_EVENT_SOURCE = "media-lake.models"

__all__ = [
    "MODELS_EVENT_SOURCE",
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
                f"lyrics-transcribe-submit: unresolved variable in audioS3Uri "
                f"{configured!r} — the referenced upstream output was not present."
            )
        if not configured.startswith("s3://"):
            raise ValueError(
                f"lyrics-transcribe-submit: audioS3Uri must be an s3:// URI, got {configured!r}"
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
        "lyrics-transcribe-submit: no ASR audio found. This node needs Audio Normalize's "
        "16 kHz mono asr_derivative — set `emit_asr_derivative: true` on that node, or "
        "pass config.audioS3Uri explicitly. It deliberately will NOT fall back to the "
        "44.1 kHz analysis master: resampling that to 16 kHz is a non-integer ratio whose "
        "aliasing costs transcription quality silently."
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
    if isinstance(configured, str) and "{{" in configured:
        # Refused, not treated as "no regions". An empty list means THE WHOLE FILE to the
        # invoke schema, so falling through on an unresolved reference transcribes the entire
        # asset and reports success. Learned on the speech path, where it cost a run, and it
        # is the same trap here.
        raise ValueError(
            f"lyrics-transcribe-submit: unresolved variable in regions {configured!r} — the "
            "referenced upstream output was not present. Falling back to the whole file "
            "would transcribe the entire asset and report success."
        )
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


def _skipped_output(*, asset_id: str, reason: str) -> NodeOutput:
    """The nothing-to-do answer, carrying every key the success path carries.

    ``job_id: None`` and ``event_source: None`` are what let ``wait-for-async-job`` pass
    straight through instead of parking forever on a job that was never submitted.
    """
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_s3_uri": None,
            "event_source": None,
            "job_id": None,
            "language": None,
            "translate": False,
            "duration_seconds": None,
            "regions": [],
            "region_count": 0,
            "model": None,
            "skipped": True,
            "skipped_reason": reason,
            "status": "skipped",
        },
        status="skipped",
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Queue the transcription and return a handle for ``wait-for-async-job``."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    model = (config.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    asset_id = (config.get("assetId") or "").strip() or data.get("asset_id") or ""
    if isinstance(asset_id, str) and "{{" in asset_id:
        raise ValueError(
            f"lyrics-transcribe-submit: unresolved variable in assetId {asset_id!r} — the "
            "referenced upstream output was not present."
        )

    # Self-skip on an upstream that found no music, matching separation and structure. The
    # detector is not built yet (B3), so this is the shape being kept ready rather than a
    # path taken today.
    if data.get("has_music") is False:
        log.info(
            JOURNAL_SKIPPED,
            extra={
                "journal_event": JOURNAL_SKIPPED,
                "asset_id": asset_id,
                "detail": "Upstream reported no music; nothing to transcribe.",
                "correlation_id": ctx.correlation_id,
            },
        )
        return _skipped_output(asset_id=asset_id, reason="no_music_detected")

    audio_s3_uri, audio_url = resolve_asr_audio(config, data)
    regions = resolve_regions(config, data)
    language = (config.get("language") or "").strip() or None
    translate = bool(config.get("translate", False))

    if ctx.models is None:
        raise RuntimeError(
            "lyrics-transcribe-submit: ctx.models is not configured; cannot reach the "
            "Models Service (MODELS_SERVICE_URL missing?)."
        )

    # Resolved HERE and passed forward, not re-resolved in collect. The clamp bound must be
    # the same number on both sides of the wait, and an asset whose duration is corrected
    # between the two steps would otherwise clamp against a different value than the one
    # the regions were chosen against.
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

    response = ctx.models.transcribe(
        model,
        # Sent alongside the s3 URI. An internal transport uses the latter; an external
        # provider needs the former, and this node does not decide which it got.
        audio_url or audio_s3_uri,
        audio_s3_uri=audio_s3_uri,
        language=language,
        translate=translate,
        regions=regions or None,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    job_id = response.get("jobId")
    if not job_id:
        raise RuntimeError(
            "The Models Service accepted the lyrics request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it. An inline "
            "response here means `async_` did not reach the service — check that the "
            "middleware forwards it."
        )

    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": job_id,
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

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "audio_s3_uri": audio_s3_uri,
            # Flat `event_source` / `job_id` at the top of `data`, NOT nested under a
            # `job_handle` key: the middleware hands the upstream's whole `data` dict to
            # the wait handler and does not project a sub-object, so nesting them makes
            # wait-for-async-job read None for both and fail while this output looks
            # correct in isolation. Cost a debugging cycle on the separation node, and the
            # comment on structure-analyze-submit is why it did not cost another here.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            # Carried across the wait because collect needs them and cannot re-derive them
            # safely: `translate` decides a payload flag, `language` is the fallback when
            # the model reports none, and `duration_seconds` is the clamp bound.
            "language": language,
            "translate": translate,
            "duration_seconds": duration_seconds,
            "regions": regions,
            "region_count": len(regions),
            "model": model,
            "skipped": False,
            "skipped_reason": None,
            "status": response.get("status"),
        }
    )
